"""Every figure of the All MT5 accounts page for a period, checked against numbers worked out by hand: the balance walk of each account, the A-book and
B-book tables, the CSV files, the spread and slippage memos, and the read-only balance check command.

Eight accounts, one deal period (today on MT5's clock): a winner, a loser, deposits and withdrawals, credit, other charges, a mixed (split) account,
a second B-book account and a disabled account. Opening balances are set first; each account's balance now is its opening balance plus what its deals moved.
"""

import csv
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from datetime import date
from decimal import Decimal

from clients.models import Client, PartnerAccount, PartnerSettlement
from clients.tests import make_owner
from ib.models import IBProfile
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, _FAKE_DAILY, DailyInfo, DealInfo, FakeManagerService
from mt5.models import GroupMapping, MT5Group
from mt5.tests.test_importer import SAMPLE

NOW = int(time.time()) - 3600
DAY = time.strftime("%Y-%m-%d", time.gmtime(NOW))


def trade(ticket, profit, swap=0.0, commission=0.0, fee=0.0, lp=False):
    """A closing sell of 1 lot opened at 1.10000; MT5's profit = price moved x 100000. lp: MT5 recorded a liquidity provider price (an A-book deal)."""
    price = round(1.1 + profit / 100000, 5)
    return DealInfo(ticket=ticket, time=NOW, action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=price, profit=profit, swap=swap, commission=commission, fee=fee,
                    comment="", price_gateway=price + 0.00005 if lp else 0.0, price_position=1.1, digits=5, contract_size=100000.0, rate_profit=1.0,
                    market_bid=price, market_ask=price + 0.0002)


def balance_deal(ticket, action, amount, commission=0.0):
    return DealInfo(ticket=ticket, time=NOW, action=action, entry=0, symbol="", volume_lots=0.0, price=0.0, profit=amount, swap=0.0, commission=commission, comment="")


# login: (group key, opening balance, deals, what the page must show: deposits, withdrawals, trade profit, swap, commission, fees, other, close, client result)
ACCOUNTS = {
    881101: ("A", 1000.0, [trade(1, 100.0, -2.0, -3.0, lp=True)], (0, 0, 100.0, -2.0, -3.0, 0.0, 0.0, 1095.0, 95.0)),                        # a winner, A-book
    881102: ("B", 500.0, [trade(2, -80.0, 0.0, -2.0, -1.0)], (0, 0, -80.0, 0.0, -2.0, -1.0, 0.0, 417.0, -83.0)),                              # a loser, B-book, with a fee
    881103: ("A", 200.0, [balance_deal(3, 2, 500.0, commission=-2.0), balance_deal(4, 2, -200.0), trade(5, 10.0, lp=True)], (500.0, 200.0, 10.0, 0, 0, 0, -2.0, 508.0, 10.0)),   # deposit (with a 2.00 fee on it) and withdrawal
    881104: ("A", 300.0, [balance_deal(6, 3, 50.0), balance_deal(7, 3, -20.0), trade(8, -5.0, lp=True)], (0, 0, -5.0, 0, 0, 0, 0.0, 295.0, -5.0)),         # credit only moves the credit
    881105: ("A", 100.0, [balance_deal(9, 4, -7.5), balance_deal(10, 5, 2.0), balance_deal(11, 6, 10.0), trade(12, 20.0, lp=True)], (0, 0, 20.0, 0, 0, 0, 4.5, 124.5, 20.0)),   # charge, correction, bonus
    881106: ("M", 400.0, [trade(13, 100.0, -2.0, -3.0, lp=True), trade(14, -40.0, 0.0, -3.0, -1.0)], (0, 0, 60.0, -2.0, -6.0, -1.0, 0.0, 451.0, 51.0)),   # one order covered by the LP, one not: split
    881107: ("B", 250.0, [trade(15, 60.0, 0.0, -1.0)], (0, 0, 60.0, 0, -1.0, 0, 0.0, 309.0, 59.0)),                                          # a second B-book account
    881108: ("A", 80.0, [trade(16, 5.0, lp=True)], (0, 0, 5.0, 0, 0, 0, 0.0, 85.0, 5.0)),                                                       # a disabled account
    881109: ("B", 10.0, [], (0, 0, 0.0, 0, 0, 0, 0.0, 10.0, 0.0)),                                                                              # a B-book account that did not trade
}
DISABLED = 881108


@override_settings(CRM_MT5_FAKE="1")
class BooksAndReconcileTests(TestCase):
    def setUp(self):
        cache.clear()
        saved = dict(_FAKE_ACCOUNTS)                  # other tests may leave accounts behind: this one counts exactly its own
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        import_groups(SAMPLE, "json")
        names = [g["name"] for g in SAMPLE["groups"]]
        MT5Group.objects.filter(name__in=names).update(currency="USD")
        mixed = MT5Group.objects.create(name="real\\C\\Mix\\STG-M", currency="USD")
        self.groups = {}
        for key, name, book in (("A", names[0], "A"), ("B", names[3], "B"), ("M", mixed.name, "mixed")):
            m, _ = GroupMapping.objects.get_or_create(group=MT5Group.objects.get(name=name))
            m.kind, m.book = "live", book
            m.save()
            self.groups[key] = name
        for login, (g, opening, deals, _) in ACCOUNTS.items():
            moved = sum(d.profit + d.swap + d.commission + d.fee for d in deals if d.action != 3)
            credit = sum(d.profit for d in deals if d.action == 3)
            _FAKE_ACCOUNTS[login] = {"name": f"Account {login}", "email": "", "group": self.groups[g], "leverage": 100, "balance": round(opening + moved, 2), "credit": credit, "deals": deals}
            self.addCleanup(_FAKE_ACCOUNTS.pop, login, None)
        original = FakeManagerService.users_in_group

        def users(svc, group):                                        # the disabled account: MT5 rights without the "enabled" bit
            out = original(svc, group)
            for u in out:
                if u.login == DISABLED:
                    u.rights = 354
            return out
        patcher = mock.patch.object(FakeManagerService, "users_in_group", users)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        self.params = {"type": "real", "from": DAY, "to": DAY}

    def page(self, **more):
        return self.client.get(reverse("staff_mt5_users"), {**self.params, **more})

    def csv_of(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"), "a mark at the start so Excel reads it as UTF-8")
        return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))

    # ---------------------------------------------------------------- 1. the balance walk of every account

    def test_every_account_adds_up_and_has_the_figures_worked_out_by_hand(self):
        st = self.page().context["settlement"]
        rows = {x["login"]: x for x in st["rows"]}
        self.assertEqual(set(rows), set(ACCOUNTS))                                               # the disabled account is in too
        for login, (_, opening, _, want) in ACCOUNTS.items():
            x = rows[login]
            got = (x["deposits"], x["withdrawals"], x["gross"], x["swap"], x["comm_only"], x["fees"], x["other"], x["close"], x["result"])
            self.assertEqual(got, tuple(float(v) for v in want), login)
            self.assertEqual(x["open"], opening, login)
            self.assertEqual(x["diff"], 0.0, f"{login}: balance at the end minus the walk")
            self.assertEqual(round(x["open"] + x["deposits"] - x["withdrawals"] + x["result"] + x["other"], 2), x["close"], login)     # the walk, written out
        self.assertEqual(st["total"]["diff"], 0.0)
        self.assertEqual(st["bad"], [])

    def test_swap_of_trades_still_open_is_shown_apart_and_not_added_to_the_swap_column(self):
        from mt5.manager_service import _FAKE_POSITIONS, PositionInfo

        def pos(login, swap):
            return PositionInfo(ticket=login, symbol="EURUSD", side="buy", volume_lots=1.0, price_open=1.1, price_current=1.1, profit=0.0, swap=swap, opened_at=NOW, login=login)
        _FAKE_POSITIONS[881101], _FAKE_POSITIONS[881102] = [pos(881101, -40.0), pos(881101, -2.5)], [pos(881102, -7.0)]
        self.addCleanup(_FAKE_POSITIONS.pop, 881101, None)
        self.addCleanup(_FAKE_POSITIONS.pop, 881102, None)
        cache.clear()
        res = self.page()
        money = res.context["money"]
        self.assertEqual(money["open_swap"]["a"], -42.5)
        self.assertEqual(money["open_swap"]["b"], -7.0)
        self.assertEqual(money["combined"], round(money["a"]["net"] + money["b"]["net"], 2))     # the open swap is in no total
        self.assertContains(res, 'id="open-swap"')
        self.assertContains(res, "still open")

    def test_the_total_line_is_the_sum_of_the_accounts_and_the_walk_adds_up_for_the_total(self):
        st = self.page().context["settlement"]
        t = st["total"]
        for key in ("deposits", "withdrawals", "gross", "swap", "commission", "fees", "other", "open", "close", "result", "lots", "credit_in", "credit_out"):
            self.assertAlmostEqual(t[key], sum(x[key] for x in st["rows"]), places=2, msg=key)
        self.assertEqual((t["deposits"], t["withdrawals"], t["other"], t["credit_in"], t["credit_out"]), (500.0, 200.0, 2.5, 50.0, 20.0))        # other: charges +4.5 (881105), a 2.00 fee on a deposit
        self.assertAlmostEqual(t["open"] + t["deposits"] - t["withdrawals"] + t["result"] + t["other"], t["close"], places=2)
        self.assertEqual(t["diff"], 0.0)

    def test_credit_is_kept_apart_and_is_in_no_balance(self):
        rows = {x["login"]: x for x in self.page().context["settlement"]["rows"]}
        self.assertEqual((rows[881104]["credit_in"], rows[881104]["credit_out"]), (50.0, 20.0))
        self.assertEqual((rows[881104]["open"], rows[881104]["close"]), (300.0, 295.0))             # 300 - 5: the credit did not move the balance
        self.assertContains(self.page(), "Credit is kept apart (given 50.00, removed 20.00)")

    def test_other_is_counted_from_the_deals_and_a_figure_that_does_not_add_up_shows_as_a_difference(self):
        """The walk can fail: here MT5's read gives 3.00 more deposit than the balance moved by (a deal counted twice)."""
        from mt5 import period
        real = period.read_period

        def wrong(first, last, until):
            found, after_end, after_open, error = real(first, last, until)
            found = {k: dict(v) for k, v in found.items()}
            found[881105]["deposits"] += 3.0
            return found, after_end, after_open, error
        with mock.patch.object(period, "read_period", wrong):
            page = self.page()
        st = page.context["settlement"]
        x = {r["login"]: r for r in st["rows"]}[881105]
        self.assertEqual((x["other"], x["plug"]), (4.5, 1.5))                                         # counted from the deals / the balancing figure (it would hide the 3.00)
        self.assertEqual(x["diff"], -3.0)
        self.assertEqual(st["bad"], [{"login": 881105, "diff": -3.0}])
        self.assertEqual(st["total"]["diff"], -3.0)
        self.assertContains(page, "1 of 9 accounts do not add up")
        self.assertContains(page, "881105 (-3.00)")

    def test_a_fee_on_a_deposit_is_other_and_not_part_of_the_deposit(self):
        x = {r["login"]: r for r in self.page().context["settlement"]["rows"]}[881103]
        self.assertEqual((x["deposits"], x["other"], x["diff"]), (500.0, -2.0, 0.0))

    # ---------------------------------------------------------------- 2. the A-book and B-book tables

    def test_the_summary_block_counts_lots_accounts_and_groups_of_each_book_and_links_to_the_tables(self):
        page = self.page()
        m = page.context["money"]
        self.assertEqual((m["a"]["lots"], m["a"]["accounts"], m["a"]["groups"]), (6.0, 6, 2))          # five A-book accounts + the A part of the mixed one; A group and mixed group
        self.assertEqual((m["b"]["lots"], m["b"]["accounts"], m["b"]["groups"]), (3.0, 4, 2))        # B-book: three accounts that traded, one that did not, and the B part of the mixed one
        for text in ("6 lots", "6 accounts", "2 groups", "4 accounts", "book=a#book-table", "book=b#book-table"):
            self.assertContains(page, text)

    def test_book_totals_equal_the_sum_of_their_accounts_and_the_summary_block(self):
        base = self.page()
        m, st, totals = base.context["money"], base.context["settlement"], base.context["totals"]
        self.assertEqual((m["a"]["gross"], m["a"]["swap"], m["a"]["commission"], m["a"]["net"]), (230.0, -4.0, -6.0, 220.0))
        self.assertEqual((m["b"]["gross"], m["b"]["swap"], m["b"]["commission"], m["b"]["net"]), (-60.0, 0.0, -8.0, -68.0))     # commission includes fees: -6 and -2
        self.assertEqual(m["combined"], 152.0)
        for side in ("a", "b"):
            table = self.page(book=side).context["book_view"]
            t = table["total"]
            self.assertEqual((t["gross"], t["swap"], round(t["comm_only"] + t["fees"], 2), t["result"]), (m[side]["gross"], m[side]["swap"], m[side]["commission"], m[side]["net"]), side)
            self.assertEqual(round(sum(x["result"] for x in table["rows"]), 2), m[side]["net"])
            self.assertEqual(t["lots"], m[side]["lots"])
            self.assertEqual((table["accounts"], table["groups"]), (m[side]["accounts"], m[side]["groups"]))
            self.assertEqual(t["company"], -m[side]["net"])
        a, b = (self.page(book=s).context["book_view"]["total"] for s in ("a", "b"))
        self.assertEqual(round(a["result"] + b["result"], 2), st["total"]["result"])                   # both tables together = the all-accounts table = the balance card
        self.assertEqual(st["total"]["result"], totals["close_pl"])
        self.assertEqual(totals["close_pl"], m["combined"])

    def test_a_mixed_account_is_in_both_tables_with_only_its_trading_columns_and_a_pure_one_is_whole(self):
        a = {x["login"]: x for x in self.page(book="a").context["book_view"]["rows"]}
        b = {x["login"]: x for x in self.page(book="b").context["book_view"]["rows"]}
        self.assertEqual(set(a), {881101, 881103, 881104, 881105, 881106, 881108})
        self.assertEqual(set(b), {881102, 881106, 881107, 881109})                                      # the account that did not trade is a line too
        self.assertEqual((a[881106]["result"], b[881106]["result"]), (95.0, -44.0))                    # the covered deal / the uncovered one
        self.assertTrue(a[881106]["mixed"] and b[881106]["mixed"])
        for key in ("deposits", "withdrawals", "other", "open", "close", "credit_in", "credit_out", "diff"):
            self.assertIsNone(a[881106][key], key)
        self.assertEqual((a[881103]["deposits"], a[881103]["withdrawals"], a[881103]["open"], a[881103]["close"]), (500.0, 200.0, 200.0, 508.0))
        self.assertEqual((b[881102]["fees"], b[881102]["comm_only"], b[881102]["result"]), (-1.0, -2.0, -83.0))

    def test_the_book_table_page_shows_the_columns_of_the_sheet_and_the_csv_has_the_same_totals(self):
        for side in ("a", "b"):
            page = self.page(book=side)
            for text in ('id="book-table"', "Balance", "Client result", "Company result", "Spread (memo)", "Slippage (memo)", "Lots", "Download CSV"):
                self.assertContains(page, text)
            table = page.context["book_view"]
            lines = self.csv_of(self.page(book=side, export="book"))
            head, body = lines[0], lines[1:1 + len(table["rows"])]
            total = lines[1 + len(table["rows"])]
            self.assertEqual(head[:6], ["Login", "Name", "Group", "Kind of line", "Deposits", "Withdrawals"])
            self.assertEqual(total[0], "TOTAL")
            col = {h: i for i, h in enumerate(head)}
            for key, name in (("gross", "Trade profit"), ("swap", "Swap"), ("comm_only", "Commission"), ("fees", "Fees"), ("result", "Client result"), ("company", "Company result"),
                              ("spread", "Spread (memo)"), ("lots", "Lots"), ("deposits", "Deposits"), ("withdrawals", "Withdrawals"), ("other", "Other"), ("diff", "Difference (check)")):
                self.assertAlmostEqual(float(total[col[name]]), table["total"][key], places=2, msg=f"{side} {name}")
                self.assertAlmostEqual(sum(float(r[col[name]] or 0) for r in body), table["total"][key], places=1, msg=f"{side} {name} lines")
            self.assertEqual([r[0] for r in body], [str(x["login"]) for x in table["rows"]])
            self.assertIn("Spread and slippage are approximate and are in no total", "\n".join(",".join(r) for r in lines))

    def test_the_all_accounts_csv_has_the_check_column_and_the_same_totals(self):
        lines = self.csv_of(self.page(export="settlement"))
        st = self.page().context["settlement"]
        head, total = lines[0], lines[1 + len(st["rows"])]
        col = {h: i for i, h in enumerate(head)}
        for key, name in (("diff", "Difference (check)"), ("lots", "Lots"), ("fees", "Fees (inside commission)"), ("credit_in", "Credit given"), ("credit_out", "Credit removed"), ("other", "Other"),
                          ("deposits", "Deposits"), ("withdrawals", "Withdrawals"), ("result", "Client result")):
            self.assertAlmostEqual(float(total[col[name]]), st["total"][key], places=2, msg=name)

    def test_the_csv_files_are_for_staff_who_handle_money(self):
        self.client.logout()
        for extra in ({"book": "a", "export": "book"}, {"book": "a", "memo": "spread", "export": "memo"}, {"book": "b", "export": "split"}):
            self.assertNotEqual(self.client.get(reverse("staff_mt5_users"), {**self.params, **extra}).status_code, 200)

    # ---------------------------------------------------------------- 3. spread and slippage memos

    def test_spread_is_in_no_balance_total_and_adds_up_by_book_symbol_and_account(self):
        page = self.page()
        m, t = page.context["money"], page.context["totals"]
        self.assertTrue(m["trusted"])
        self.assertEqual((m["a"]["spread"], m["b"]["spread"]), (60.0, 30.0))              # half of 20 points on 1 lot, each of the nine deals: 6 A-book, 3 B-book
        self.assertEqual(t["close_pl"], 152.0)                                              # the spread (90) is inside the trade profit: never added to it
        st = page.context["settlement"]
        self.assertEqual(st["total"]["spread"], 90.0)
        self.assertEqual(st["total"]["diff"], 0.0)
        for x in st["rows"]:
            self.assertEqual(round(x["gross"] + x["swap"] + x["commission"], 2), x["result"])     # no spread, no slippage in the result
        for side, want in (("a", 60.0), ("b", 30.0)):
            view = self.page(book=side, memo="spread").context["memo_view"]
            self.assertEqual(view["total"]["spread"], want)
            self.assertEqual(round(sum(x["spread"] for x in view["symbols"]), 2), want)
            self.assertEqual(round(sum(x["spread"] for x in view["accounts"]), 2), want)
            self.assertEqual([x["symbol"] for x in view["symbols"]], ["EURUSD"])
        a = self.page(book="a", memo="spread").context["memo_view"]
        self.assertEqual((a["total"]["deals"], a["total"]["lots"], len(a["accounts"])), (6, 6.0, 6))

    def test_the_spread_drill_down_page_and_csv(self):
        page = self.page(book="a", memo="spread")
        for text in ('id="memo-detail"', 'id="spread-symbols"', 'id="spread-accounts"', "estimated, includes our markup", "Spread settings of the groups", "Download CSV"):
            self.assertContains(page, text)
        lines = self.csv_of(self.page(book="a", memo="spread", export="memo"))
        totals = [r for r in lines if r and r[0] == "TOTAL"]
        self.assertEqual(len(totals), 2)
        self.assertEqual([float(r[3]) for r in totals][0], 60.0)                              # the symbols table
        self.assertEqual(float(totals[1][5]), 60.0)                                            # the accounts table

    def test_the_slippage_drill_down_is_filled_from_the_bridge_and_says_when_there_is_none(self):
        page = self.page(book="b", memo="slippage")
        self.assertContains(page, 'id="slip-detail"')
        self.assertContains(page, "slippage including our markup, pending Tools for Brokers")
        url = reverse("staff_mt5_slippage_orders")
        got = self.client.get(url, {"from": DAY, "to": DAY, "book": "b"}).json()
        self.assertIn("not set up", got["nodata"])
        self.assertIn("dates", self.client.get(url, {"from": "x", "to": DAY, "book": "b"}).json()["nodata"])
        self.assertIn("book", self.client.get(url, {"from": DAY, "to": DAY}).json()["nodata"])

    @override_settings(TP_API_URL="http://bridge.invalid", TP_USERNAME="u", TP_PASSWORD="p", TP_PLATFORM_NAME="MT5")
    def test_the_slippage_drill_down_gives_symbols_accounts_and_orders(self):
        from portal import tp_api
        rows = [{"ID": "1", "PlatformEntityID": "9001", "Direction": "Buy", "Symbol": "EURUSD", "BookType": 1, "MtOrderType": "MarketOpen", "Volume": 100000, "ContractSize": 100000,
                 "PlatformRequestPrice": 1.1, "PlatformExecutionPrice": 1.1002, "UsdPriceConversionRate": 1.0, "Login": "881102"}]
        mt5 = [{"Deal": 9001, "Order": 5001, "LotVolume": 1.0}]
        with mock.patch.object(tp_api, "deals", return_value=rows), mock.patch.object(tp_api, "mt5_deals", return_value=mt5):
            got = self.client.get(reverse("staff_mt5_slippage_orders"), {"from": DAY, "to": DAY, "book": "b"}).json()
        self.assertEqual(got["totals"]["money"], 20.0)
        self.assertEqual((got["symbols"], got["accounts"]), ([{"symbol": "EURUSD", "orders": 1, "lots": 1.0, "money": 20.0}], [{"login": "881102", "money": 20.0}]))
        self.assertEqual([(o["order"], o["legs"], o["lots_ok"], o["money"]) for o in got["orders"]], [("5001", 1, True, 20.0)])
        self.assertEqual(got["check"], {"orders": 1, "no_mt5": 0, "lots_differ": 0})
        self.assertEqual(got["left"], 0)

    def test_the_spread_settings_need_the_live_server_and_say_so(self):
        got = self.client.get(reverse("staff_mt5_spread_settings"), {"from": DAY, "to": DAY, "book": "a"}).json()
        self.assertIn("live MT5 server", got["nodata"])

    def test_the_scripts_of_the_drill_down_pages_are_valid_javascript(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed here")
        for extra in ({}, {"book": "a"}, {"book": "b", "memo": "spread"}, {"book": "a", "memo": "slippage"}):
            html = self.page(**extra).content.decode()
            for i, code in enumerate(re.findall(r"<script>(.*?)</script>", html, re.S)):
                with tempfile.TemporaryDirectory() as d:
                    path = os.path.join(d, f"s{i}.js")
                    open(path, "w", encoding="utf-8").write(code)
                    done = subprocess.run([node, "--check", path], capture_output=True, text=True)
                    self.assertEqual(done.returncode, 0, f"{extra} script {i}: {done.stderr[:300]}")

    # ---------------------------------------------------------------- the check command

    def reports(self, close_shift=0.0):
        """MT5's own end-of-day reports: the balance at the close of the day before and of the day itself (stamped with the day they close)."""
        day_start = NOW - NOW % 86400
        out = []
        for login, (g, opening, deals, want) in ACCOUNTS.items():
            out.append(DailyInfo(login=login, time=day_start - 1, balance=opening, credit=0.0, floating=0.0, equity=opening, group=self.groups[g]))
            out.append(DailyInfo(login=login, time=day_start + 86399, balance=want[7] + (close_shift if login == 881103 else 0.0), credit=0.0, floating=0.0, equity=0.0, group=self.groups[g]))
        return out

    def run_command(self):
        out = io.StringIO()
        call_command("check_balance_walk", "--from", DAY, "--to", DAY, stdout=out)
        return out.getvalue()

    def test_the_command_passes_when_every_account_adds_up_and_agrees_with_mt5s_reports(self):
        _FAKE_DAILY[:] = self.reports()
        self.addCleanup(_FAKE_DAILY.clear)
        text = self.run_command()
        self.assertIn("Accounts walked: 9", text)
        self.assertIn("Every account adds up to 0.00 and agrees with MT5's reports.", text)
        self.assertIn("Nothing was changed.", text)
        self.assertNotIn("FAIL", text)
        for password in ("b" * 12, "Account 881101"):
            self.assertNotIn(password, text)                                                    # no password, no name

    def test_the_command_lists_an_account_whose_closing_balance_differs_from_mt5s_report(self):
        _FAKE_DAILY[:] = self.reports(close_shift=2.5)
        self.addCleanup(_FAKE_DAILY.clear)
        text = self.run_command()
        self.assertIn("FAIL", text)
        self.assertIn("881103", text)
        self.assertIn("differs from MT5's report by -2.50", text)
        self.assertNotIn("Every account adds up", text)

    def test_the_command_says_so_when_mt5_gives_no_daily_reports(self):
        _FAKE_DAILY.clear()
        text = self.run_command()
        self.assertIn("Accounts walked: 9", text)
        self.assertIn("Every account adds up to 0.00.", text)

    def test_the_command_lists_the_deals_of_one_account_to_six_decimals_and_the_accounts_without_a_report(self):
        _FAKE_DAILY.clear()
        out = io.StringIO()
        call_command("check_balance_walk", "--from", DAY, "--to", DAY, "--login", "881103", "--login", "999999", "--missing", stdout=out)
        text = out.getvalue()
        self.assertIn("Accounts with no MT5 report for the last day: 9 of 9", text)           # the fake server gave no report at all
        self.assertIn("Account 881103: deals of", text)
        for want in ("balance", "500.000000", "-200.000000", "-2.000000", "Sums of the 3 balance deals", "all together 308.000000",
                     "each deal on its own then added 308.00", "difference 0.00"):
            self.assertIn(want, text)
        self.assertIn("Account 999999", text)
        self.assertIn("not in the walk", text)
        self.assertIn("Nothing was changed.", text)

    def test_credit_deals_are_listed_but_left_out_of_the_balance_sums(self):
        out = io.StringIO()
        call_command("check_balance_walk", "--from", DAY, "--to", DAY, "--login", "881104", stdout=out)
        text = out.getvalue()
        self.assertIn("credit (credit)", text)
        self.assertIn("Sums of the 1 balance deals", text)
        self.assertIn("all together -5.000000", text)

    # ---------------------------------------------------------------- 5. client money, the company's result and the B-book split by group

    def partner(self, code, logins, c, a, b, *, correction=None):
        """A partner with linked accounts and a saved settlement run with this split. Only what the CRM stores; nothing here touches MT5."""
        user = get_user_model().objects.create_user(f"{code.lower()}@example.test", password="p" * 12)
        ib = IBProfile.objects.create(client=Client.objects.create(user=user, country="AE"), code=code, status="active")
        for login in logins:
            PartnerAccount.objects.create(partner=ib, login=login)
        if c is not None:
            self.run_of(ib, c, a, b, corrects=correction)
        return ib

    def run_of(self, ib, c, a, b, corrects=None):
        run = PartnerSettlement(partner=ib, partner_code=ib.code, start=date(2026, 1, 1), end=date(2026, 1, 31), c_pct=Decimal(c), a_pct=Decimal(a), b_pct=Decimal(b),
                                t_usd=Decimal("0"), partner_usd=Decimal("0"), a_usd=Decimal("0"), b_usd=Decimal("0"), check_ok=True, source="manual", corrects=corrects)
        run.save()
        return run

    def split_page(self):
        return self.page(book="b").context["book_view"]["split"]

    def test_client_money_is_its_own_line_and_is_not_in_the_company_result(self):
        page = self.page()
        t = page.context["totals"]
        results = sum(x["result"] for x in page.context["settlement"]["rows"])
        self.assertEqual(round(results, 2), 152.0)                                                       # the clients won 152.00 in all
        self.assertEqual(t["close_company_pl"], -152.0)                                                  # the company lost exactly that: the other side of the clients' trading result
        self.assertEqual(t["close_balance"], 3294.5)                                                     # the client money is a different figure
        self.assertNotEqual(abs(t["close_company_pl"]), t["close_balance"])
        self.assertContains(page, "Client money held on")
        self.assertContains(page, "(liability, not profit): 3,294.50")
        self.assertContains(page, "Company result: -152.00 (company lost)")
        self.assertContains(page, "not in the company result and nothing is taken from the company result for it")
        self.assertContains(page, 'id="client-money"')
        self.assertContains(page, 'id="company-pl"')

    def test_the_company_result_is_minus_trade_profit_swap_commission_and_fees_only(self):
        t = self.page().context["totals"]
        self.assertEqual(round(t["close_gross"] + t["close_swap"] + t["close_commission_all"], 2), t["close_pl"])
        self.assertEqual(t["close_company_pl"], -t["close_pl"])
        self.assertEqual((t["close_gross"], t["close_swap"], t["close_commission_all"]), (170.0, -4.0, -14.0))        # profit 100-80+10-5+20+100-40+60+5; swap -2-2; commission and fees -3-3-7-1

    def test_a_group_with_no_split_shows_no_split_set_and_is_not_divided(self):
        sp = self.split_page()
        self.assertEqual([(r["status"], r["note"]) for r in sp["rows"]], [("none", "No split set")] * 2)
        self.assertEqual((sp["total"]["set"], sp["total"]["not_set"], sp["total"]["result"], sp["total"]["not_split_result"]), (0, 2, -68.0, -68.0))
        page = self.page(book="b")
        self.assertContains(page, 'id="split-grid"')
        self.assertContains(page, "No split set")
        self.assertContains(page, "not divided")

    def test_a_partner_without_a_saved_run_gives_no_split_either(self):
        self.partner("NORUN001", [881102, 881107, 881109], None, None, None)
        self.assertEqual({r["status"] for r in self.split_page()["rows"]}, {"none"})

    def test_a_saved_split_divides_the_group_result_and_the_parts_add_up_to_the_cent(self):
        self.partner("SPLIT001", [881102, 881107, 881109], "50", "10", "40")
        sp = self.split_page()
        done = {r["group"]: r for r in sp["rows"]}[self.groups["B"]]
        self.assertEqual((done["status"], done["c"], done["a"], done["b"], done["result"]), ("set", 50.0, 10.0, 40.0, -24.0))
        self.assertEqual((done["c_amt"], done["a_amt"], done["b_amt"]), (-12.0, -2.4, -9.6))
        self.assertEqual(done["c"] + done["a"] + done["b"], 100.0)                                       # the split is 100 per group
        self.assertEqual(Decimal(str(done["c_amt"])) + Decimal(str(done["a_amt"])) + Decimal(str(done["b_amt"])), Decimal(str(done["result"])))
        self.assertTrue(done["ok"] and sp["parts_ok"])
        other = {r["group"]: r for r in sp["rows"]}["real\\C\\Mix\\STG-M"]
        self.assertEqual((other["status"], other["note"], other["a_amt"]), ("none", "No split set", None))          # the mixed account's group has none
        self.assertEqual((sp["total"]["set"], sp["total"]["not_set"]), (1, 1))

    def test_a_cent_lost_to_rounding_is_in_the_last_part_so_the_parts_still_add_up(self):
        self.partner("ODD00001", [881106], "33.33", "33.33", "33.34")                                  # the B part of the mixed account: -44.00
        row = {r["group"]: r for r in self.split_page()["rows"]}["real\\C\\Mix\\STG-M"]
        self.assertEqual(row["result"], -44.0)
        self.assertEqual((row["c_amt"], row["a_amt"], row["b_amt"]), (-14.67, -14.67, -14.66))
        self.assertEqual(Decimal(str(row["c_amt"])) + Decimal(str(row["a_amt"])) + Decimal(str(row["b_amt"])), Decimal("-44.00"))

    def test_the_split_used_is_the_latest_run_that_no_correction_replaced(self):
        ib = self.partner("FIX00001", [881102, 881107, 881109], "50", "10", "40")
        first = ib.settlements.get()
        self.run_of(ib, "20", "30", "50", corrects=first)
        row = {r["group"]: r for r in self.split_page()["rows"]}[self.groups["B"]]
        self.assertEqual((row["c"], row["a"], row["b"]), (20.0, 30.0, 50.0))

    def test_a_group_whose_accounts_have_different_splits_or_only_some_a_split_is_not_divided(self):
        self.partner("ONE00001", [881102], "50", "10", "40")
        self.partner("TWO00001", [881107], "0", "100", "0")
        row = {r["group"]: r for r in self.split_page()["rows"]}[self.groups["B"]]
        self.assertEqual((row["status"], row["c_amt"], row["a_amt"]), ("differs", None, None))
        self.assertIn("different splits", row["note"])
        PartnerAccount.objects.filter(login=881107).delete()                                           # now one has a split and two have none
        row = {r["group"]: r for r in self.split_page()["rows"]}[self.groups["B"]]
        self.assertEqual(row["status"], "differs")
        self.assertIn("2 of 3 account(s) have no split saved", row["note"])

    def test_the_group_totals_equal_the_b_book_total_of_the_page_and_of_the_table(self):
        self.partner("SPLIT002", [881102, 881107, 881109], "50", "10", "40")
        self.partner("SPLIT003", [881106], "0", "25", "75")
        page = self.page(book="b")
        sp = page.context["book_view"]["split"]
        self.assertEqual(sp["total"]["result"], -68.0)
        self.assertEqual(sp["total"]["result"], page.context["money"]["b"]["net"])                       # the summary block's B-book total
        self.assertEqual(sp["total"]["result"], page.context["book_view"]["total"]["result"])           # the table of accounts
        self.assertEqual(round(sum(r["result"] for r in sp["rows"]), 2), sp["total"]["result"])
        self.assertTrue(sp["matches_page"] and sp["matches_table"] and sp["parts_ok"])
        self.assertEqual((sp["total"]["c_amt"], sp["total"]["a_amt"], sp["total"]["b_amt"]), (-12.0, -2.4 + -11.0, -9.6 + -33.0))
        self.assertEqual(round(sp["total"]["c_amt"] + sp["total"]["a_amt"] + sp["total"]["b_amt"], 2), sp["total"]["split_result"])
        self.assertEqual(sp["total"]["split_result"], -68.0)
        self.assertContains(page, "equals the B-book total of the summary block, -68.00")

    def test_the_split_csv_totals_equal_the_page(self):
        self.partner("SPLIT004", [881102, 881107, 881109], "50", "10", "40")
        page = self.page(book="b")
        sp = page.context["book_view"]["split"]
        lines = self.csv_of(self.page(book="b", export="split"))
        head = lines[0]
        self.assertEqual(head[:10], ["Group", "Accounts", "Client / partner %", "A-book %", "B-book %", "Client result", "Client / partner part", "Passed to A-book (LP)", "Our B-book amount", "Our profit / loss (company side)"])
        self.assertTrue(head[10].startswith("Client balance on "))
        total = next(x for x in lines if x and x[0] == "TOTAL")
        col = {h: i for i, h in enumerate(head)}
        self.assertEqual(float(total[col["Client result"]]), sp["total"]["result"])
        for key, name in (("c_amt", "Client / partner part"), ("a_amt", "Passed to A-book (LP)"), ("b_amt", "Our B-book amount"), ("our_pl", "Our profit / loss (company side)")):
            self.assertEqual(float(total[col[name]]), sp["total"][key], key)
        body = [x for x in lines[1:] if x and x[0] not in ("TOTAL", "") and x[0] in {r["group"] for r in sp["rows"]}]
        self.assertEqual(len(body), len(sp["rows"]))
        self.assertAlmostEqual(sum(float(x[col["Client result"]]) for x in body), float(total[col["Client result"]]), places=2)
        self.assertIn("No split set", [x[col["Client / partner %"]] for x in body])                      # the group without a split says so in the file too
        self.assertTrue(any(x and x[0] == "B-book total on the page" and len(x) > 2 and x[2] == "equal" for x in lines))

    # ---------------------------------------------------------------- 6. the Owner types the split of a group; client balance and our profit / loss

    def save_split(self, group, c, a, b, do="save", **more):
        return self.client.post(reverse("staff_mt5_book_split_save"), {"group": group, "c": c, "a": a, "b": b, "do": do, "next": "/clients/mt5/?book=b", **more}, follow=True)

    def test_the_owner_types_a_split_for_a_group_and_the_table_divides_with_it(self):
        from clients.models import AuditLog, BookGroupSplit
        res = self.save_split(self.groups["B"], "0", "30", "70")
        self.assertContains(res, "saved: client 0%, A-book 30%, B-book 70%")
        row = BookGroupSplit.objects.get()
        self.assertEqual((row.group_name, row.c_pct, row.a_pct, row.b_pct), (self.groups["B"], 0, 30, 70))
        sp = self.split_page()
        done = {r["group"]: r for r in sp["rows"]}[self.groups["B"]]
        self.assertEqual((done["status"], done["source"], done["result"]), ("set", "group", -24.0))
        self.assertEqual((done["c_amt"], done["a_amt"], done["b_amt"]), (0.0, -7.2, -16.8))             # clients lost 24.00: 7.20 passed to the LP, 16.80 ours
        self.assertEqual(done["our_pl"], 16.8)                                                           # we gained what our part of the clients' loss is
        self.assertTrue(AuditLog.objects.filter(action="book_split_saved", detail__contains="0.00/30.00/70.00").exists())
        self.assertContains(self.page(book="b"), "(typed here)")

    def test_the_client_balance_and_our_profit_and_loss_of_each_group(self):
        self.save_split(self.groups["B"], "10", "20", "70")
        sp = self.split_page()
        done = {r["group"]: r for r in sp["rows"]}[self.groups["B"]]
        self.assertEqual(done["balance"], 736.0)                                                         # 417 + 309 + 10: the three pure B-book accounts at the end
        mixed = {r["group"]: r for r in sp["rows"]}["real\\C\\Mix\\STG-M"]
        self.assertEqual((mixed["balance"], mixed["no_balance"]), (0.0, 1))                              # a mixed account's balance cannot be split between the books
        self.assertEqual(sp["total"]["balance"], 736.0)
        self.assertTrue(sp["matches_balance"])
        self.assertEqual(sp["total"]["our_pl"], round(-sp["total"]["b_amt"], 2))
        self.assertEqual((done["c_amt"], done["a_amt"], done["b_amt"], done["our_pl"]), (-2.4, -4.8, -16.8, 16.8))
        self.assertEqual(round(done["c_amt"] + done["a_amt"] + done["b_amt"], 2), done["result"])
        self.assertContains(self.page(book="b"), "Our profit / loss")

    def test_a_split_that_does_not_add_up_to_100_or_a_group_that_does_not_exist_is_refused(self):
        from clients.models import BookGroupSplit
        self.assertContains(self.save_split(self.groups["B"], "10", "20", "60"), "must be 100%")
        self.assertContains(self.save_split(self.groups["B"], "-10", "60", "50"), "a percentage is from 0 to 100")
        self.assertContains(self.save_split(self.groups["B"], "abc", "50", "50"), "write a number")
        self.assertContains(self.save_split("real\\Nowhere", "0", "50", "50"), "not known")
        self.assertFalse(BookGroupSplit.objects.exists())

    def test_only_the_owner_may_change_a_split(self):
        from clients.models import BookGroupSplit
        from core.models import ensure_roles
        from django.contrib.auth.models import Group
        ensure_roles()
        finance = get_user_model().objects.create_user("fin", password="f" * 12, is_staff=True)
        finance.groups.add(Group.objects.get(name="Finance"))
        self.client.force_login(finance)
        res = self.client.post(reverse("staff_mt5_book_split_save"), {"group": self.groups["B"], "c": "0", "a": "50", "b": "50", "do": "save"})
        self.assertEqual(res.status_code, 403)
        self.assertFalse(BookGroupSplit.objects.exists())
        page = self.page(book="b")                                                                      # finance sees the table, without the edit boxes
        self.assertContains(page, 'id="split-grid"')
        self.assertNotContains(page, "Save split")
        self.assertContains(page, "Only the Owner can type or change a split")
        self.client.logout()
        self.assertNotEqual(self.client.post(reverse("staff_mt5_book_split_save"), {"group": self.groups["B"], "c": "0", "a": "50", "b": "50"}).status_code, 200)

    def test_the_owner_sees_an_edit_box_for_every_group_and_can_remove_a_typed_split(self):
        from clients.models import AuditLog, BookGroupSplit
        page = self.page(book="b")
        self.assertContains(page, "Save split", count=2)                                                # two groups, two edit boxes
        self.assertNotContains(page, "Remove the typed split")
        self.save_split(self.groups["B"], "0", "100", "0")
        self.assertContains(self.page(book="b"), "Remove the typed split", count=1)
        res = self.save_split(self.groups["B"], "", "", "", do="clear")
        self.assertContains(res, "was removed")
        self.assertFalse(BookGroupSplit.objects.exists())
        self.assertEqual({r["status"] for r in self.split_page()["rows"]}, {"none"})
        self.assertTrue(AuditLog.objects.filter(action="book_split_cleared").exists())

    def test_a_split_typed_for_the_group_wins_over_the_partners_run(self):
        self.partner("WIN00001", [881102, 881107, 881109], "50", "10", "40")
        row = {r["group"]: r for r in self.split_page()["rows"]}[self.groups["B"]]
        self.assertEqual((row["source"], row["c"]), ("partner", 50.0))
        self.save_split(self.groups["B"], "0", "0", "100")
        row = {r["group"]: r for r in self.split_page()["rows"]}[self.groups["B"]]
        self.assertEqual((row["source"], row["c"], row["a"], row["b"], row["our_pl"]), ("group", 0.0, 0.0, 100.0, 24.0))

    def test_the_csv_has_the_balance_and_our_profit_and_loss_and_the_totals_match(self):
        self.save_split(self.groups["B"], "0", "30", "70")
        sp = self.page(book="b").context["book_view"]["split"]
        lines = self.csv_of(self.page(book="b", export="split"))
        head = lines[0]
        col = {h: i for i, h in enumerate(head)}
        total = next(x for x in lines if x and x[0] == "TOTAL")
        self.assertEqual(float(total[col["Our profit / loss (company side)"]]), sp["total"]["our_pl"])
        self.assertEqual(float(total[col[next(h for h in head if h.startswith("Client balance"))]]), sp["total"]["balance"])
        row = next(x for x in lines if x and x[0] == self.groups["B"])
        self.assertEqual((row[col["Split from"]], float(row[col["Our profit / loss (company side)"]])), ("typed for the group", 16.8))

    def test_the_edit_form_sends_the_owner_back_to_the_same_table(self):
        page = self.page(book="b")
        m = re.search(r'name="next" value="([^"]+#split-table)"', page.content.decode())
        self.assertIsNotNone(m)
        res = self.client.post(reverse("staff_mt5_book_split_save"), {"group": self.groups["B"], "c": "0", "a": "40", "b": "60", "do": "save", "next": m.group(1).replace("&amp;", "&")})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res["Location"].startswith(reverse("staff_mt5_users") + "?"))
        self.assertTrue(res["Location"].endswith("book=b#split-table"))
        self.assertEqual(self.client.get(res["Location"]).status_code, 200)
        res = self.client.post(reverse("staff_mt5_book_split_save"), {"group": self.groups["B"], "c": "0", "a": "40", "b": "60", "do": "save", "next": "?from=2026-01-01&book=b"})
        self.assertEqual(res.status_code, 302)                                                          # a bare "?query" address is not taken for a view name

    # ---------------------------------------------------------------- 7. accounts the Owner marks "treat as demo"

    def mark(self, logins, do="add", **more):
        return self.client.post(reverse("staff_mt5_demo_marks"), {"logins": logins, "login": logins, "do": do, "note": "test account", "next": "/clients/mt5/", **more}, follow=True)

    def test_a_marked_account_is_left_out_of_the_real_accounts_totals_and_tables_and_listed_with_the_demo_ones(self):
        from clients.models import AuditLog, DemoMark
        before = self.page().context
        res = self.mark("881101, 881102")
        self.assertContains(res, "Treated as demo from now on: 881101, 881102")
        self.assertEqual(sorted(DemoMark.objects.values_list("login", flat=True)), [881101, 881102])
        ctx = self.page().context
        logins = {x["login"] for x in ctx["settlement"]["rows"]}
        self.assertEqual(logins, set(ACCOUNTS) - {881101, 881102})                                       # not in the account-by-account table
        self.assertEqual(ctx["settlement"]["total"]["result"], round(before["settlement"]["total"]["result"] - 95.0 + 83.0, 2))      # the winner (+95) and the B loser (-83) are out
        self.assertEqual(ctx["money"]["a"]["accounts"], before["money"]["a"]["accounts"] - 1)
        self.assertEqual(ctx["money"]["b"]["accounts"], before["money"]["b"]["accounts"] - 1)
        self.assertEqual(self.page(book="b").context["book_view"]["total"]["result"], -68.0 + 83.0)
        self.assertEqual({x["login"] for x in self.page(type="demo").context["rows"]}, {881101, 881102})                # the demo list has them
        self.assertTrue(AuditLog.objects.filter(action="demo_mark_added", detail__contains="881101").exists())
        self.assertContains(self.page(), 'id="demo-marks-list"')
        self.assertContains(self.page(), "Count it by its group again")

    def test_the_balance_check_command_leaves_a_marked_account_out_too(self):
        self.mark("881108")
        out = io.StringIO()
        call_command("check_balance_walk", "--from", DAY, "--to", DAY, stdout=out)
        self.assertIn("Accounts walked: 8 ", out.getvalue())

    def test_the_owner_can_count_a_marked_account_by_its_group_again(self):
        from clients.models import DemoMark
        self.mark("881101")
        self.assertNotIn(881101, {x["login"] for x in self.page().context["settlement"]["rows"]})
        res = self.mark("881101", do="remove")
        self.assertContains(res, "counted by its group again")
        self.assertFalse(DemoMark.objects.exists())
        self.assertIn(881101, {x["login"] for x in self.page().context["settlement"]["rows"]})

    def test_only_the_owner_marks_accounts_and_bad_numbers_are_refused(self):
        from clients.models import DemoMark
        from core.models import ensure_roles
        from django.contrib.auth.models import Group
        self.assertContains(self.mark("12ab, 881101"), "not a number: 12ab")
        self.assertContains(self.mark("  "), "Write the account numbers")
        self.assertFalse(DemoMark.objects.exists())
        ensure_roles()
        finance = get_user_model().objects.create_user("fin2", password="f" * 12, is_staff=True)
        finance.groups.add(Group.objects.get(name="Finance"))
        self.client.force_login(finance)
        self.assertEqual(self.client.post(reverse("staff_mt5_demo_marks"), {"logins": "881101", "do": "add"}).status_code, 403)
        self.assertFalse(DemoMark.objects.exists())
        self.assertNotContains(self.page(), "Treat as demo</button>")                                    # no add box for anyone but the Owner
        self.client.logout()
        self.assertNotEqual(self.client.post(reverse("staff_mt5_demo_marks"), {"logins": "881101", "do": "add"}).status_code, 200)

    def test_marking_twice_changes_nothing_and_a_login_not_on_the_server_is_listed_as_such(self):
        from clients.models import DemoMark
        self.mark("881101")
        self.assertContains(self.mark("881101"), "already marked")
        self.mark("999000")
        self.assertEqual(DemoMark.objects.count(), 2)
        self.assertContains(self.page(), "not on the MT5 server now")
