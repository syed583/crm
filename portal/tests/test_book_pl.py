"""A-book / B-book profit on Live P/L (real accounts only, with a date range from MT5's deals), the three separate tick boxes
on All MT5 accounts, and setting each group's book on Group mapping."""

import time
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.tests import test_all_mt5_views as _views_tests
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, MT5Group


def _credit_deal(n, amount):
    return DealInfo(ticket=n, time=int(time.time()) - 3600, action=3, entry=0, symbol="", volume_lots=0.0, price=0.0, profit=amount,
                    swap=0.0, commission=0.0, comment="")


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class BookProfitTests(TestCase):
    setUp = _views_tests.AccountTypeGroupAndPeriodTests.setUp            # real A-book 60002 (300), real B-book 60001 (500), demo 60003 (10,000), with deals yesterday
    logins = _views_tests.AccountTypeGroupAndPeriodTests.logins

    def dates(self):
        today = timezone.localdate()
        return {"from": str(today - timedelta(days=7)), "to": str(today)}

    def feed(self, **params):
        return self.client.get(reverse("live_pnl_json"), {"scope": "everyone", **params}).json()

    def test_every_real_account_has_its_book_and_demo_is_left_out(self):
        d = self.feed()
        books = {r["login"]: (r["kind"], r["book"]) for r in d["rows"]}
        self.assertEqual(books[60001], ("real", "B"))
        self.assertEqual(books[60002], ("real", "A"))
        self.assertEqual(books[60003], ("demo", ""))
        per = {b["book"]: b for b in d["books"]}
        self.assertEqual(list(per), ["A", "B", "mixed", "unset"])
        self.assertEqual((per["A"]["accounts"], per["A"]["balance"]), (1, 300.0))
        self.assertEqual((per["B"]["accounts"], per["B"]["balance"]), (1, 500.0))
        self.assertEqual(sum(b["accounts"] for b in d["books"]), 2)              # the demo account is in no book
        self.assertNotIn("period", d)                                              # no dates: MT5 deals are not read

    def test_closed_profit_per_book_for_the_dates(self):
        d = self.feed(**self.dates())
        per = {b["book"]: b for b in d["books"]}
        self.assertEqual((per["B"]["period_pl"], per["B"]["period_trades"], per["B"]["period_deposits"]), (117.0, 1, 1000.0))
        self.assertEqual((per["A"]["period_pl"], per["A"]["period_withdrawals"]), (-50.0, 100.0))
        self.assertEqual(sum(b["period_pl"] for b in d["books"]), 67.0)            # the demo's 5,000 closed profit is not counted
        self.assertEqual(d["period"]["from"], self.dates()["from"])
        rows = {r["login"]: r for r in d["rows"]}
        self.assertEqual(rows[60001]["period"]["pl"], 117.0)

    def test_each_book_shows_trade_profit_swap_commission_and_fees_apart(self):
        now = int(time.time())
        _FAKE_ACCOUNTS[60002]["deals"].append(DealInfo(ticket=99, time=now - 3600, action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=1.1, profit=40.0,
                                                       swap=-6.0, commission=-4.0, comment="", fee=-1.0))
        cache.clear()
        d = self.feed(**self.dates())
        per = {b["book"]: b for b in d["books"]}
        # B-book (60001): profit 120, commission -3.  A-book (60002): -50 and 40 with swap -6, commission -4, fee -1
        self.assertEqual((per["B"]["period_gross"], per["B"]["period_swap"], per["B"]["period_commission"], per["B"]["period_fees"]), (120.0, 0.0, -3.0, 0.0))
        self.assertEqual((per["A"]["period_gross"], per["A"]["period_swap"], per["A"]["period_commission"], per["A"]["period_fees"]), (-10.0, -6.0, -4.0, -1.0))
        for b in (per["A"], per["B"]):                                                                    # the pieces add up to the net closed P/L
            self.assertEqual(round(b["period_gross"] + b["period_swap"] + b["period_commission"] + b["period_fees"], 2), b["period_pl"])
        page = self.client.get(reverse("live_pnl"), self.dates())
        for text in ("of which trade profit", "of which swap", "of which commission", "of which fees"):
            self.assertContains(page, text)

    def test_a_group_with_no_book_still_counts_as_book_not_set(self):
        g = MT5Group.objects.create(name=r"real\B\Std\NOBOOK", currency="USD", present_in_last_import=True, account_count=1)
        GroupMapping.objects.create(group=g, kind="live", book="")
        _FAKE_ACCOUNTS[60009] = {"name": "Nob", "email": "", "group": g.name, "leverage": 100, "balance": 40.0, "credit": 0.0, "deals": []}
        per = {b["book"]: b for b in self.feed()["books"]}
        self.assertEqual((per["unset"]["accounts"], per["unset"]["balance"]), (1, 40.0))
        r = self.client.get(reverse("live_pnl"))
        self.assertEqual(r.context["unset_books"], 1)
        self.assertContains(r, "real group(s) with accounts have no book set")

    def test_groups_on_mt5_but_not_imported_are_named(self):
        self.assertIn(r"demo\Practice", self.feed()["groups_not_in_crm"])         # the demo group is on MT5 but not in the group list
        self.assertNotIn(r"real\X\AA-A", self.feed()["groups_not_in_crm"])

    def test_page_with_dates_shows_the_book_table_and_boxes(self):
        r = self.client.get(reverse("live_pnl"), self.dates())
        self.assertEqual(r.status_code, 200)
        for text in ("A-book and B-book", "Fetch from MT5", "Accounts with credit only", "CRM clients only", "Show credit figures",
                     "Sort books by", 'value="real" checked', "Closed P/L</th>"):
            self.assertContains(r, text)
        self.assertNotContains(self.client.get(reverse("live_pnl")), "Closed P/L</th>")

    def test_three_separate_boxes_on_all_mt5_accounts(self):
        _FAKE_ACCOUNTS[60001]["credit"] = 25.0
        _FAKE_ACCOUNTS[60002]["deals"].append(_credit_deal(90, 40.0))
        cache.clear()
        self.assertEqual(self.logins(credit="1"), [60001])                          # holds credit now
        self.assertEqual(self.logins(crm="1"), [])                                  # no CRM clients in this set
        self.assertEqual(self.logins(credmove="1", **self.dates()), [60002])         # credit given in the dates
        self.assertEqual(self.logins(credmove="1"), [60001, 60002, 60003])          # no dates: the box does nothing
        r = self.client.get(reverse("staff_mt5_users"), {"credit": "1", "sort": "credit"})
        self.assertContains(r, 'name="credit" value="1" checked')
        self.assertContains(r, "Credit given or removed in the dates")

    def test_group_mapping_lists_and_filters_each_book(self):
        g = MT5Group.objects.create(name=r"real\B\Std\NOBOOK", currency="USD", present_in_last_import=True, account_count=3)
        GroupMapping.objects.create(group=g, kind="live", book="")
        r = self.client.get(reverse("group_mapping"))
        c = r.context["group_counts"]
        self.assertEqual((c["book_A"], c["book_B"], c["book_mixed"], c["book_unset"], c["book_unset_accounts"]), (1, 1, 0, 1, 3))
        names = lambda resp: sorted(grp.name for _, grp in resp.context["rows"])  # noqa: E731
        self.assertEqual(names(self.client.get(reverse("group_mapping"), {"kind": "live", "book": "unset"})), [r"real\B\Std\NOBOOK"])
        self.assertEqual(names(self.client.get(reverse("group_mapping"), {"kind": "live", "book": "B"})), [r"real\X\BB-B"])
        self.assertContains(r, "Real groups with no book")

    def test_the_dates_summary_reads_in_plain_words(self):
        _FAKE_ACCOUNTS[60002]["deals"].append(_credit_deal(91, 40.0))
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", **self.dates()})
        t = r.context["totals"]
        self.assertEqual((t["period_pl_abs"], t["period_net_abs"], t["period_credit_net"], t["period_days"]), (67.0, 900.0, 40.0, 8))
        self.assertEqual(round(t["close_open"] + t["close_deposits"] - t["close_withdrawals"] + t["close_pl"] + t["close_other"], 2), t["close_balance"])
        for text in ("What happened to the clients' money", "Clients won in trading", "$67", "$1,000", "$100", "$40 given", "trades closed", "demo left out",
                     "Open trades are still running", "Client money"):
            self.assertContains(r, text)

    def test_closing_balance_on_the_last_day(self):
        today = timezone.localdate()
        end = today - timedelta(days=10)
        _FAKE_ACCOUNTS[60002]["deals"].append(_credit_deal(92, 40.0))          # credit given after that day
        _FAKE_ACCOUNTS[60002]["credit"] = 40.0
        _FAKE_ACCOUNTS[60002]["deals"].append(DealInfo(ticket=93, time=int(time.time()) - 15 * 86400, action=4, entry=0, symbol="", volume_lots=0.0,
                                                       price=0.0, profit=-5.0, swap=0.0, commission=0.0, comment=""))   # a charge inside the dates
        _FAKE_ACCOUNTS[60004] = {"name": "New", "email": "", "group": r"real\X\AA-A", "leverage": 100, "balance": 75.0, "credit": 0.0, "deals": [],
                                 "registration": int(time.time()) - 86400}            # opened after that day
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "from": str(end - timedelta(days=30)), "to": str(end), "sort": "close"})
        rows = {x["login"]: x["close"] for x in r.context["rows"]}
        # 60001 today 500; after the last day: deposit 1000, commission -3, closed +120 -> 500 - 1117; in the dates: closed +999
        self.assertEqual(rows[60001], {"balance": -617.0, "credit": 0.0, "open": -1616.0, "other": 0.0})
        # 60002 today 300 and credit 40; after the last day: -50 closed, -100 withdrawn, +40 credit; in the dates: a -5 charge
        self.assertEqual(rows[60002], {"balance": 450.0, "credit": 0.0, "open": 455.0, "other": -5.0})
        self.assertIsNone(rows[60004])
        t = r.context["totals"]
        self.assertEqual((t["close_balance"], t["close_credit"], t["close_accounts"], t["close_later"]), (-167.0, 0.0, 2, 1))
        # the statement adds up: opening + deposits - withdrawals + P/L + other = closing
        self.assertEqual(round(t["close_open"] + t["close_deposits"] - t["close_withdrawals"] + t["close_pl"] + t["close_other"], 2), t["close_balance"])
        self.assertEqual((t["close_open"], t["close_pl"], t["close_other"]), (-1161.0, 999.0, -5.0))
        self.assertEqual([x["login"] for x in r.context["rows"]][:2], [60002, 60001])  # highest closing balance first
        self.assertContains(r, "Balance on")
        self.assertContains(r, "money in")
        self.assertContains(r, "opened after")
        # a last day of today: the closing balance is today's balance, no extra MT5 read
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", **self.dates()})
        self.assertEqual({x["login"]: x["close"]["balance"] for x in r.context["rows"] if x["close"]}[60001], 500.0)

    def test_whole_dollars_put_the_minus_before_the_dollar(self):
        from trading.templatetags.dict_extras import usd0
        self.assertEqual([usd0(x) for x in (-118.5, 14332.5, 0, -0.4, 1234567.49)], ["−$119", "$14,333", "$0", "$0", "$1,234,567"])

    def test_live_floating_pl_in_the_dates_summary(self):
        from mt5.manager_service import _FAKE_POSITIONS, PositionInfo
        _FAKE_POSITIONS[60001] = [PositionInfo(1, "EURUSD", "buy", 1.0, 1.1, 1.2, -12.5, 0.0, 0, 60001)]
        _FAKE_POSITIONS[60003] = [PositionInfo(2, "EURUSD", "buy", 1.0, 1.1, 1.2, 99.0, 0.0, 0, 60003)]     # demo: left out
        self.addCleanup(_FAKE_POSITIONS.clear)
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", **self.dates()})
        t = r.context["totals"]
        self.assertEqual((t["usd_positions"], t["usd_in_market"], t["profit"]), (1, 1, -12.5))        # the demo's open trade is left out
        self.assertEqual(t["equity"], round(t["balance"] + t["credit"] + t["profit"], 2))               # balance + credit + floating = equity
        self.assertContains(r, "Open trades are still running")
        self.assertContains(r, "−$13")                                         # -12.5 rounds to -13
        self.assertTrue(t["close_is_now"])                                           # the last day is today
        self.assertContains(r, "equity now")
        self.assertEqual(t["close_balance"], t["balance"])                           # today: the closing balance is the balance now
        past = timezone.localdate() - timedelta(days=3)
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "from": str(past - timedelta(days=5)), "to": str(past)})
        self.assertContains(r, "Open trades are still running")                      # live floating shows for past dates too

    def test_client_money_is_deposits_less_withdrawals_plus_pl_and_live_floating(self):
        from mt5.manager_service import _FAKE_POSITIONS, PositionInfo
        _FAKE_POSITIONS[60001] = [PositionInfo(1, "EURUSD", "buy", 1.0, 1.1, 1.2, -12.5, 0.0, 0, 60001)]
        self.addCleanup(_FAKE_POSITIONS.clear)
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "sort": "money", **self.dates()})
        rows = {x["login"]: x["money"] for x in r.context["rows"]}
        self.assertEqual(rows[60001], 1104.5)            # deposit 1000 - 0 + closed 117 + floating -12.5
        self.assertEqual(rows[60002], -150.0)            # 0 - 100 + closed -50 + no open trades
        self.assertEqual(r.context["totals"]["money"], 954.5)
        self.assertEqual([x["login"] for x in r.context["rows"]], [60001, 60002])
        self.assertContains(r, "deposits &minus; withdrawals + trading + floating")
        self.assertContains(r, "-150.00")

    def test_open_positions_box_per_symbol_and_list(self):
        from mt5.manager_service import _FAKE_POSITIONS, PositionInfo
        _FAKE_POSITIONS[60001] = [PositionInfo(1, "EURUSD", "buy", 1.0, 1.1, 1.2, -12.5, -0.5, 0, 60001),
                                  PositionInfo(2, "XAUUSD", "sell", 0.3, 2300.0, 2290.0, 30.0, 0.0, 0, 60001)]
        _FAKE_POSITIONS[60002] = [PositionInfo(3, "EURUSD", "sell", 0.4, 1.1, 1.09, 4.0, 0.0, 0, 60002)]
        _FAKE_POSITIONS[60003] = [PositionInfo(4, "EURUSD", "buy", 9.0, 1.1, 1.2, 900.0, 0.0, 0, 60003)]   # demo, filtered out below
        self.addCleanup(_FAKE_POSITIONS.clear)
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real"})
        sym = {v["symbol"]: v for v in r.context["open_symbols"]}
        self.assertEqual((sym["EURUSD"]["positions"], sym["EURUSD"]["accounts"], sym["EURUSD"]["buy"], sym["EURUSD"]["sell"], sym["EURUSD"]["net"], sym["EURUSD"]["profit"]),
                         (2, 2, 1.0, 0.4, 0.6, -9.0))
        self.assertEqual((sym["XAUUSD"]["sell"], sym["XAUUSD"]["net"]), (0.3, -0.3))
        self.assertEqual(r.context["open_total"], 3)                                   # the demo position is not in this view
        self.assertEqual([p["ticket"] for p in r.context["open_list"]], [2, 1, 3])     # largest profit or loss first
        self.assertContains(r, "Open positions now")
        self.assertContains(r, 'href="#openpos"')
        self.assertContains(r, "0.30 sell")
        r = self.client.get(reverse("staff_mt5_users"), {"type": "demo"})
        self.assertEqual(r.context["open_total"], 1)

    def test_opening_balance_counts_deals_stamped_ahead_of_utc(self):
        """MT5 stamps deals on its own clock, often hours ahead of UTC: a deal made just now must still come off today's balance."""
        from unittest import mock
        from mt5.manager_service import FakeManagerService
        ahead = int(time.time()) + 3 * 3600                                   # the server clock runs 3 hours ahead
        _FAKE_ACCOUNTS[60002]["deals"].append(DealInfo(ticket=94, time=ahead - 600, action=2, entry=0, symbol="", volume_lots=0.0, price=0.0,
                                                       profit=500.0, swap=0.0, commission=0.0, comment=""))
        _FAKE_ACCOUNTS[60002]["balance"] = 800.0                              # the deposit is already in today's balance
        cache.clear()
        with mock.patch.object(FakeManagerService, "server_time", return_value=ahead):
            end = timezone.localdate() - timedelta(days=10)
            r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "from": str(end - timedelta(days=5)), "to": str(end)})
        rows = {x["login"]: x["close"] for x in r.context["rows"]}
        self.assertEqual(rows[60002]["open"], 450.0)                         # 800 - 500 - (-150): the same as before the deposit
        self.assertEqual(rows[60002]["balance"], 450.0)

    def test_a_refused_deal_read_shows_an_error_not_wrong_balances(self):
        from mt5.manager_service import _FAKE_DEALS_FAIL
        _FAKE_DEALS_FAIL.append(1)
        self.addCleanup(_FAKE_DEALS_FAIL.clear)
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", **self.dates()})
        self.assertIn("Could not read the deals", r.context["period_error"])
        self.assertContains(r, "Could not read MT5")

    def test_check_command_compares_with_mt5_daily_reports(self):
        from io import StringIO
        from django.core.management import call_command
        from mt5.manager_service import _FAKE_DAILY, DailyInfo
        day = timezone.localdate() - timedelta(days=10)
        prev = day - timedelta(days=1)
        import calendar
        stamp = calendar.timegm(prev.timetuple()) + 23 * 3600                 # 23:00 on the day before, server clock
        _FAKE_DAILY.extend([DailyInfo(60001, stamp, -617.0, 0.0, 0.0, -617.0), DailyInfo(60002, stamp, 460.0, 0.0, 0.0, 460.0),
                            DailyInfo(70000, stamp, 55.0, 0.0, 0.0, 55.0)])
        self.addCleanup(_FAKE_DAILY.clear)
        out = StringIO()
        call_command("check_opening_balance", "--date", str(day), stdout=out)
        text = out.getvalue()
        self.assertIn(f"reports stamped {prev:%d %b}: 3 accounts, 1 agree with the page", text)
        self.assertIn("Balance by the page (balance now minus deals since): -167.00", text)
        self.assertIn("difference 10.00", text)
        self.assertIn("60002 | page 450.00 | MT5 report 460.00 | difference 10.00", text)
        self.assertIn("no longer on the server (archived or deleted; the page cannot see them): 1, balance 55.00", text)
        self.assertIn("Nothing was changed.", text)
        self.assertNotIn("Bee", text)                                         # no names

    def test_the_start_balance_is_the_same_whatever_the_last_day(self):
        """Picking a later To date must not move 'Balance on <From>', even when trades happen between the two looks."""
        import calendar
        from unittest import mock
        from mt5.manager_service import FakeManagerService
        start = timezone.localdate() - timedelta(days=60)
        t1 = int(time.time())

        def opening(to, at):
            with mock.patch.object(FakeManagerService, "server_time", return_value=at):
                r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "from": str(start), "to": str(to)})
            return r.context["totals"]["close_open"], r.context["totals"]

        first, _ = opening(start + timedelta(days=29), t1)                       # 1 Sep to 30 Sep
        # a minute later the client deposits 250 and closes a trade for -40: today's balance moves, the start balance must not
        _FAKE_ACCOUNTS[60002]["deals"] += [DealInfo(ticket=95, time=t1 + 30, action=2, entry=0, symbol="", volume_lots=0.0, price=0.0, profit=250.0,
                                                    swap=0.0, commission=0.0, comment=""),
                                           DealInfo(ticket=96, time=t1 + 40, action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=1.1, profit=-40.0,
                                                    swap=0.0, commission=0.0, comment="")]
        _FAKE_ACCOUNTS[60002]["balance"] += 210.0
        cache.clear()                                                            # the page reads MT5 again
        later, t = opening(timezone.localdate() - timedelta(days=1), t1 + 60)    # 1 Sep to yesterday
        self.assertEqual(first, later)
        self.assertEqual(round(t["close_open"] + t["close_deposits"] - t["close_withdrawals"] + t["close_pl"] + t["close_other"], 2), t["close_balance"])
        same, _ = opening(start + timedelta(days=29), t1 + 60)                   # back to 30 Sep: still the same
        self.assertEqual(first, same)

    def test_no_page_errors_for_any_filter(self):
        """Every combination of the boxes, sorts, dates and views on the pages built here opens without an error."""
        from itertools import product
        from mt5.manager_service import _FAKE_POSITIONS, PositionInfo
        _FAKE_POSITIONS[60001] = [PositionInfo(1, "EURUSD", "buy", 1.0, 1.1, 1.2, -12.5, 0.0, 0, 60001)]
        self.addCleanup(_FAKE_POSITIONS.clear)
        _FAKE_ACCOUNTS[60002]["registration"] = int(time.time()) - 86400
        cache.clear()
        today = timezone.localdate()
        dates = [{}, self.dates(), {"from": str(today - timedelta(days=100)), "to": str(today - timedelta(days=70))},
                 {"from": str(today), "to": str(today - timedelta(days=5))}, {"from": "not-a-date"}, {"to": str(today)}, {"from": "2020-01-01", "to": "2030-01-01"}]
        sorts = ["balance", "equity", "last", "registered", "login", "name", "group", "positions", "credit", "close", "money", "pl", "pl_low", "bogus"]
        boxes = [{}, {"credit": "1"}, {"crm": "1"}, {"credmove": "1"}, {"deposit": "1"}, {"credit": "1", "crm": "1", "credmove": "1", "deposit": "1"}]
        url = reverse("staff_mt5_users")
        for d, srt, box in product(dates, sorts, boxes):
            for extra in ({}, {"type": ["real_a", "demo"]}, {"view": "mt5only", "per": "all"}, {"type": "real", "group": r"real\X\AA-A", "page": "99"}):
                params = {**d, "sort": srt, **box, **extra}
                self.assertEqual(self.client.get(url, params).status_code, 200, params)
        for d in dates:
            for scope in ("everyone", "crm", "all", "group", "folder"):
                params = {**d, "scope": scope, "group": r"real\X\AA-A" if scope == "group" else ("real" if scope == "folder" else "")}
                self.assertEqual(self.client.get(reverse("live_pnl"), params).status_code, 200, params)
                self.assertEqual(self.client.get(reverse("live_pnl_json"), params).status_code, 200, params)
        for d in dates:                                                                    # the CSV download for any dates, with every box ticked
            for box in boxes:
                self.assertEqual(self.client.get(url, {**d, **box, "export": "csv", "sort": "money"}).status_code, 200, (d, box))
        for d in dates:                                                                    # the Trade costs page: any dates, types, group and refresh
            for extra in ({}, {"group": r"real\X\AA-A"}, {"group": "nothing"}, {"type": ["real_a", "demo"]}, {"type": "bogus"}, {"refresh": "1"}):
                self.assertEqual(self.client.get(reverse("trade_costs"), {**d, **extra}).status_code, 200, (d, extra))
        for q in ({}, {"kind": "live", "book": "unset"}, {"book": "A"}, {"book": "zzz"}, {"kind": "demo", "book": "B", "status": "with_accounts"}):
            self.assertEqual(self.client.get(reverse("group_mapping"), q).status_code, 200, q)

    def test_real_and_the_four_book_boxes_go_together(self):
        url = reverse("staff_mt5_users")
        r = self.client.get(url, {"type": "real"})
        self.assertEqual(r.context["acct_types"], ["real", "real_a", "real_b", "real_mixed", "real_unset"])   # Real ticks all four books
        for b in ("real_a", "real_b", "real_mixed", "real_unset"):
            self.assertContains(r, f'value="{b}" checked')
        # untick B-book (Real goes off with it): the B-book account is left out
        r = self.client.get(url, {"type": ["real_a", "real_mixed", "real_unset"]})
        self.assertNotIn("real", r.context["acct_types"])
        self.assertEqual(sorted(x["login"] for x in r.context["rows"]), [60002])
        self.assertNotContains(r, 'value="real" checked')
        self.assertNotContains(r, 'value="real_b" checked')
        # all four books ticked one by one is Real again
        r = self.client.get(url, {"type": ["real_a", "real_b", "real_mixed", "real_unset"]})
        self.assertEqual(r.context["acct_types"][0], "real")
        self.assertContains(r, 'value="real" checked')
        # with Demo as well
        r = self.client.get(url, {"type": ["real", "demo"]})
        self.assertEqual(sorted(x["login"] for x in r.context["rows"]), [60001, 60002, 60003])

    def test_credit_accounts_and_deposit_accounts_boxes(self):
        _FAKE_ACCOUNTS[60001]["credit"] = 25.0                                     # holds credit now
        _FAKE_ACCOUNTS[60002]["credit"] = 15.0
        _FAKE_ACCOUNTS[60003]["credit"] = 500.0                                    # demo
        cache.clear()
        url = reverse("staff_mt5_users")
        r = self.client.get(url, {"type": "real"})
        self.assertEqual(r.context["credit_box"], {"accounts": 2, "total": 40.0})     # demo left out of the real view
        self.assertContains(r, "Credit accounts")
        self.assertContains(r, "Deposit accounts")
        self.assertIsNone(r.context["deposit_box"])                                  # no dates: a link to the last 30 days instead
        self.assertIn("deposit=1", r.context["deposit_link"])
        self.assertIn("from=", r.context["deposit_link"])
        # with demo ticked as well: its credit is counted and added up
        r = self.client.get(url, {"type": ["real", "demo"]})
        self.assertEqual(r.context["credit_box"], {"accounts": 3, "total": 540.0})
        # ticking the credit box lists only those accounts; the link then clears it
        r = self.client.get(url, {"type": "real", "credit": "1"})
        self.assertEqual(sorted(x["login"] for x in r.context["rows"]), [60001, 60002])
        self.assertNotIn("credit=1", r.context["credit_link"])
        self.assertIn("type=real", r.context["credit_link"])
        # deposits in the dates: only 60001 deposited 1000, 60002 deposited nothing
        r = self.client.get(url, {"type": "real", **self.dates()})
        self.assertEqual(r.context["deposit_box"], {"accounts": 1, "total": 1000.0})
        self.assertContains(r, "Deposit accounts")
        self.assertIn("deposit=1", r.context["deposit_link"])
        r = self.client.get(url, {"type": "real", "deposit": "1", **self.dates()})
        self.assertEqual([x["login"] for x in r.context["rows"]], [60001])
        self.assertNotIn("deposit=1", r.context["deposit_link"])
        self.assertContains(r, 'name="deposit" value="1"')                           # kept through the filter form below
        # both boxes at once
        _FAKE_ACCOUNTS[60002]["credit"] = 0.0
        cache.clear()
        r = self.client.get(url, {"type": "real", "credit": "1", "deposit": "1", **self.dates()})
        self.assertEqual([x["login"] for x in r.context["rows"]], [60001])
        # a deposit tick without dates does nothing (and does not fail)
        self.assertEqual(self.client.get(url, {"type": "real", "deposit": "1"}).status_code, 200)

    def test_csv_export_for_the_finance_team(self):
        import csv
        from io import StringIO
        from clients.models import AuditLog
        _FAKE_ACCOUNTS[60001]["credit"] = 25.0
        _FAKE_ACCOUNTS[60001]["name"] = "=cmd|calc"                                    # a name that would run as a formula in a spreadsheet
        cache.clear()
        url = reverse("staff_mt5_users")
        r = self.client.get(url, {"type": "real", "export": "csv"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Type"].startswith("text/csv"))
        self.assertRegex(r["Content-Disposition"], r'attachment; filename="mt5-accounts-real-\d{4}-\d{2}-\d{2}\.csv"')
        text = r.content.decode("utf-8")
        self.assertTrue(text.startswith("﻿"))                                      # Excel reads it as UTF-8
        rows = list(csv.reader(StringIO(text.lstrip("﻿"))))
        head = rows[0]
        self.assertEqual(head[:2], ["Login", "Name"])
        for column in ("Balance", "Credit", "Equity", "Floating P/L", "Book", "MT5 group"):
            self.assertIn(column, head)
        by_login = {row[0]: dict(zip(head, row)) for row in rows[1:] if row and row[0].isdigit()}
        self.assertEqual(sorted(by_login), ["60001", "60002"])                          # the real accounts only; the demo is not in this view
        a = by_login["60001"]
        self.assertEqual((a["Balance"], a["Credit"], a["Type"], a["Book"]), ("500.0", "25.0", "Real", "B-book"))
        self.assertEqual(a["Name"], "'=cmd|calc")                                       # made safe
        total = next(row for row in rows if row and row[0] == "TOTAL")
        self.assertEqual(dict(zip(head, total))["Credit"], "25.0")
        self.assertIn(["Account types", "real"], rows)
        self.assertTrue(AuditLog.objects.filter(action="accounts_exported").exists())
        # with dates the period columns and their totals are there
        r = self.client.get(url, {"type": "real", "export": "csv", **self.dates()})
        rows = list(csv.reader(StringIO(r.content.decode("utf-8").lstrip("﻿"))))
        head = rows[0]
        for column in ("Deposits", "Withdrawals", "Closed P/L (net)", "of which trade profit", "of which swap", "of which commission", "of which fees",
                       "Closed trades", "Credit given", "Credit removed"):
            self.assertIn(column, head)
        a = {row[0]: dict(zip(head, row)) for row in rows[1:] if row and row[0].isdigit()}["60001"]
        self.assertEqual((a["Deposits"], a["Closed P/L (net)"]), ("1000.0", "117.0"))
        self.assertEqual((a["of which trade profit"], a["of which swap"], a["of which commission"], a["of which fees"]), ("120.0", "0.0", "-3.0", "0.0"))
        total = dict(zip(head, next(row for row in rows if row and row[0] == "TOTAL")))
        self.assertEqual((total["Deposits"], total["Withdrawals"], total["Closed P/L (net)"]), ("1000.0", "100.0", "67.0"))
        self.assertEqual((total["of which trade profit"], total["of which commission"]), ("70.0", "-3.0"))     # 120 - 50, and the 3 commission
        # boxes and filters apply, and the download is not cut into pages
        r = self.client.get(url, {"type": "real", "credit": "1", "export": "csv", "per": "10"})
        logins = [row[0] for row in csv.reader(StringIO(r.content.decode("utf-8").lstrip("﻿"))) if row and row[0].isdigit()]
        self.assertEqual(logins, ["60001"])

    def test_the_export_button_is_on_the_page_and_only_money_roles_can_download(self):
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real"})
        self.assertContains(r, "Download for finance (CSV)")
        self.assertContains(r, "export=csv")
        from django.contrib.auth.models import Group
        from core.models import ensure_roles
        ensure_roles()
        sales = get_user_model().objects.create_user("sales", password="p" * 12, is_staff=True)           # staff without a money role
        sales.groups.add(Group.objects.get(name="Sales"))
        self.client.force_login(sales)
        page = self.client.get(reverse("staff_mt5_users"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Download for finance")
        self.assertEqual(self.client.get(reverse("staff_mt5_users"), {"export": "csv"}).status_code, 403)
        finance = get_user_model().objects.create_user("fin", password="p" * 12, is_staff=True)           # Finance may download
        finance.groups.add(Group.objects.get(name="Finance"))
        self.client.force_login(finance)
        self.assertContains(self.client.get(reverse("staff_mt5_users")), "Download for finance")
        self.assertEqual(self.client.get(reverse("staff_mt5_users"), {"export": "csv"}).status_code, 200)

    def bridge(self, *args):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("check_balance_bridge", *args, stdout=out)
        return out.getvalue()

    def test_the_bridge_check_counts_other_from_the_deals_and_agrees(self):
        today = timezone.localdate()
        _FAKE_ACCOUNTS[60002]["deals"].append(DealInfo(ticket=95, time=int(time.time()) - 86400, action=4, entry=0, symbol="", volume_lots=0.0,
                                                       price=0.0, profit=-5.0, swap=0.0, commission=0.0, comment=""))          # a charge
        _FAKE_ACCOUNTS[60001]["deals"].append(DealInfo(ticket=96, time=int(time.time()) - 86400, action=5, entry=0, symbol="", volume_lots=0.0,
                                                       price=0.0, profit=7.5, swap=0.0, commission=0.0, comment=""))           # a correction
        cache.clear()
        text = self.bridge("--from", str(today - timedelta(days=10)), "--to", str(today), "--type", "real")
        self.assertIn("Charge", text)
        self.assertIn("Correction", text)
        self.assertRegex(text, r"Charge\s+1 deals\s+-5\.00")
        self.assertRegex(text, r"Correction\s+1 deals\s+7\.50")
        self.assertIn("counted straight from the deals (charges, corrections, bonus, commissions, taxes ...): 2.50", text)
        self.assertIn("Difference: 0.00", text)
        self.assertIn("the bridge is exact", text)
        self.assertIn("Nothing was changed.", text)
        self.assertNotIn("Bee", text)                                                                                           # no names

    def test_the_bridge_check_names_accounts_whose_opening_had_to_be_guessed(self):
        today = timezone.localdate()
        # registered 5 days ago on MT5, yet it has deals from 40 days ago: its opening cannot be worked out from the deals
        _FAKE_ACCOUNTS[60001]["registration"] = int(time.time()) - 5 * 86400
        cache.clear()
        text = self.bridge("--from", str(today - timedelta(days=50)), "--to", str(today), "--type", "real")
        self.assertIn("NOT exact", text)
        self.assertIn("60001 |", text)
        self.assertIn("opened during the dates", text)

    def test_the_period_figures_stop_at_the_moment_the_balances_were_read(self):
        """A deal booked after the balances were read must not be in the deposits or the trading result, or it would fall into 'Other'."""
        from unittest import mock
        from mt5.manager_service import FakeManagerService
        now = int(time.time())
        _FAKE_ACCOUNTS[60002]["deals"].append(DealInfo(ticket=97, time=now + 30, action=2, entry=0, symbol="", volume_lots=0.0, price=0.0, profit=250.0,
                                                       swap=0.0, commission=0.0, comment=""))          # a deposit 30 seconds after the read
        today = timezone.localdate()
        url = reverse("staff_mt5_users")
        cache.clear()
        with mock.patch.object(FakeManagerService, "server_time", return_value=now):
            r = self.client.get(url, {"type": "real", "from": str(today - timedelta(days=5)), "to": str(today)})
        self.assertEqual({x["login"]: x["period"]["deposits"] for x in r.context["rows"]}[60002], 0.0)       # not counted yet
        cache.clear()
        with mock.patch.object(FakeManagerService, "server_time", return_value=now + 60):
            r = self.client.get(url, {"type": "real", "from": str(today - timedelta(days=5)), "to": str(today)})
        self.assertEqual({x["login"]: x["period"]["deposits"] for x in r.context["rows"]}[60002], 250.0)     # counted once the read is later


    def test_swap_commission_and_fees_are_shown_apart_from_the_trade_profit(self):
        now = int(time.time())
        _FAKE_ACCOUNTS[60002]["deals"].append(DealInfo(ticket=98, time=now - 3600, action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=1.1, profit=40.0,
                                                       swap=-6.0, commission=-4.0, comment="", fee=-1.0))
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", **self.dates()})
        t = r.context["totals"]
        # 60001: profit 120, commission -3 (and the 999 deal is outside the dates); 60002: -50 and 40 with swap -6, commission -4, fee -1
        self.assertEqual((t["period_gross"], t["period_swap"], t["period_commission"], t["period_fees"]), (110.0, -6.0, -7.0, -1.0))
        self.assertEqual(round(t["period_gross"] + t["period_swap"] + t["period_commission"] + t["period_fees"], 2), t["period_pl"])   # the pieces add up
        self.assertContains(r, "profit $110")
        self.assertContains(r, "swap −$6")
        self.assertContains(r, "commission −$8 (fees included)")           # commission -7 and fee -1, shown together
        text = self.bridge("--from", self.dates()["from"], "--to", self.dates()["to"], "--type", "real")
        self.assertIn("trade profit 110.00, swap -6.00, commission -7.00, fees -1.00", text)

    def test_trade_costs_show_the_real_spread_and_slippage_per_symbol(self):
        from io import StringIO
        from django.core.management import call_command
        now = int(time.time())
        mk = lambda n, action, price, bid, ask, gateway=0.0, login=60001: DealInfo(                       # noqa: E731
            ticket=n, time=now - 100 * n, action=action, entry=0, symbol="EURUSD", volume_lots=1.0, price=price, profit=0.0, swap=0.0,
            commission=0.0, comment="", market_bid=bid, market_ask=ask, price_gateway=gateway, digits=5)
        _FAKE_ACCOUNTS[60001]["deals"] += [
            mk(201, 0, 1.10025, 1.10000, 1.10020),              # buy: spread 20 points, executed 5 points above the ask -> slippage +5
            mk(202, 1, 1.09990, 1.10000, 1.10020),              # sell: spread 20, executed 10 below the bid -> slippage +10
            mk(203, 0, 1.10025, 1.10000, 1.10020, 1.10010),     # a hedged buy: the LP gave 1.10010, the client paid 1.10025 -> broker kept 15
            DealInfo(ticket=204, time=now - 50, action=0, entry=0, symbol="XAUUSD", volume_lots=1.0, price=2300.0, profit=0.0, swap=0.0,
                     commission=0.0, comment=""),                                                          # no quote recorded on this one
        ]
        _FAKE_ACCOUNTS[60003]["deals"].append(mk(205, 0, 1.2, 1.0, 1.1, login=60003))                        # a demo account: not in the real view
        cache.clear()
        today = timezone.localdate()
        out = StringIO()
        call_command("check_trade_costs", "--from", str(today - timedelta(days=3)), "--to", str(today), stdout=out)
        text = out.getvalue()
        # 3 trades come from the shared test accounts (yesterday, no quote recorded) and 4 are added here; 3 of those carry a quote
        self.assertIn("Trades (buy and sell deals): 7   carrying the market quote at that moment: 3 (43%)", text)
        eur = next(line for line in text.splitlines() if line.startswith("EURUSD"))
        cols = eur.split()
        self.assertEqual(cols[1:3], ["6", "3"])                                       # six EURUSD trades, three of them with a quote
        self.assertAlmostEqual(float(cols[3]), 20.0, places=1)                       # the average spread, in points
        self.assertAlmostEqual(float(cols[4]), 6.67, places=2)                       # (5 + 10 + 5) / 3
        self.assertEqual(cols[6], "1")                                                # one hedged
        self.assertAlmostEqual(float(cols[7]), 15.0, places=2)                       # the LP difference
        gold = next(line for line in text.splitlines() if line.startswith("XAUUSD"))
        self.assertEqual(gold.split()[1:3], ["1", "0"])                               # a trade without a quote is counted but not averaged
        self.assertIn("Nothing was changed.", text)
        self.assertNotIn("6000", text)                                                # no logins

    def trade_cost_deals(self, profit_for_closed=200.0):
        now = int(time.time())
        mk = lambda n, action, price, entry=0, open_price=0.0, profit=0.0, login=60001: DealInfo(       # noqa: E731
            ticket=n, time=now - 100 * n, action=action, entry=entry, symbol="EURUSD", volume_lots=2.0, price=price, profit=profit, swap=0.0,
            commission=0.0, comment="", market_bid=1.10000, market_ask=1.10020, digits=5, tick_size=0.00001, tick_value=1.0, price_position=open_price)
        _FAKE_ACCOUNTS[60001]["deals"] += [mk(301, 0, 1.10025), mk(302, 0, 1.10020), mk(303, 1, 1.10100, entry=1, open_price=1.10000, profit=profit_for_closed)]
        cache.clear()

    def test_the_trade_costs_page_shows_points_and_checked_dollars(self):
        self.trade_cost_deals()
        r = self.client.get(reverse("trade_costs"), {"from": self.dates()["from"], "to": self.dates()["to"]})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["trusted"])
        eur = next(s for s in r.context["data"]["symbols"] if s["symbol"] == "EURUSD" and s["quoted"] == 3)
        self.assertAlmostEqual(eur["spread_pts"], 20.0, places=4)
        self.assertAlmostEqual(eur["spread_usd"], 3 * 20.0, places=2)                  # 3 quoted trades, half-spread $20 each (10 ticks x $1 x 2 lots)
        for text in ("Trade costs", "Per symbol", "Spread paid", "Worst fills", "Dollar check passed", "EURUSD"):
            self.assertContains(r, text)

    def test_the_dollars_are_hidden_when_the_formula_does_not_match_mt5s_profit(self):
        self.trade_cost_deals(profit_for_closed=57.0)                                 # MT5 booked 57 where the formula says 200
        r = self.client.get(reverse("trade_costs"), self.dates())
        self.assertFalse(r.context["trusted"])
        self.assertContains(r, "Dollar figures are hidden")
        self.assertNotContains(r, "Spread paid</th>")
        self.assertContains(r, "Avg spread (pts)")                                     # the points stay

    def test_trade_costs_is_for_money_roles_only_and_is_in_the_menu(self):
        from django.contrib.auth.models import Group
        from core.models import ensure_roles
        self.assertContains(self.client.get(reverse("live_pnl")), reverse("trade_costs"))
        ensure_roles()
        sales = get_user_model().objects.create_user("sales2", password="p" * 12, is_staff=True)
        sales.groups.add(Group.objects.get(name="Sales"))
        self.client.force_login(sales)
        self.assertIn(self.client.get(reverse("trade_costs")).status_code, (302, 403))      # sent away, like Live P/L
        self.assertNotContains(self.client.get(reverse("dashboard")), reverse("trade_costs"))   # and no menu link

    def test_the_command_shows_the_dollar_check_the_median_and_the_worst_fills(self):
        from io import StringIO
        from django.core.management import call_command
        self.trade_cost_deals()
        out = StringIO()
        call_command("check_trade_costs", "--from", self.dates()["from"], "--to", self.dates()["to"], stdout=out)
        text = out.getvalue()
        self.assertIn("Dollar check:", text)
        self.assertIn("passed, dollars are shown.", text)
        self.assertIn("median slip", text)
        self.assertIn("worst fills against the quote", text)
        self.assertNotIn("6000", text)                                                 # no logins

    def trade_cost_text(self, *extra):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("check_trade_costs", "--from", self.dates()["from"], "--to", self.dates()["to"], *extra, stdout=out)
        return out.getvalue()

    def test_the_command_prints_the_book_table_and_the_b_book_result(self):
        self.trade_cost_deals()
        text = self.trade_cost_text()
        self.assertIn("Where the money is, by book", text)
        self.assertIn("Group by group", text)
        self.assertIn("Groups: all", text)
        b_line = next(line for line in text.splitlines() if line.startswith("B-book "))
        self.assertIn("317.00", b_line)                                                  # clients' net 317.00 on 60001: the broker's result is -317.00
        self.assertIn("-317.00", text)
        self.assertIn("real\\X\\BB-B", text)
        self.assertIn("real\\X\\AA-A", text)
        self.assertNotIn("6000", text)                                                   # no logins

    def test_the_command_shows_full_group_names_and_kept_vs_lp_for_every_hedged_book(self):
        long_name = "real\\X\\A-VERY-LONG-GROUP-NAME-THAT-GOES-PAST-THE-COLUMN-USD-1"
        _FAKE_ACCOUNTS[60001]["group"] = long_name                                        # still the B-book account
        g = MT5Group.objects.create(name=long_name, present_in_last_import=True)
        GroupMapping.objects.create(group=g, kind="live", book="B")
        self.trade_cost_deals()
        _FAKE_ACCOUNTS[60001]["deals"].append(DealInfo(                                   # one hedged deal on the B-book account
            ticket=398, time=int(time.time()) - 60, action=0, entry=0, symbol="EURUSD", volume_lots=1.0, price=1.10025, profit=0.0, swap=0.0,
            commission=0.0, comment="", market_bid=1.10000, market_ask=1.10020, price_gateway=1.10010, digits=5, tick_size=0.00001, tick_value=1.0))
        cache.clear()
        text = self.trade_cost_text()
        row = next(line for line in text.splitlines() if line.startswith(long_name))      # the whole name, not cut
        self.assertIn("15.00", row)                                                      # 15 ticks x $1 x 1 lot kept
        b_line = next(line for line in text.splitlines() if line.startswith("B-book "))
        self.assertIn("15.00", b_line)                                                   # the B-book row shows it too

    def test_the_command_can_be_limited_to_one_group_or_to_groups_containing_text(self):
        from django.core.management.base import CommandError
        self.trade_cost_deals()
        one = self.trade_cost_text("--group", "real\\X\\BB-B")
        self.assertIn("Groups: 1 chosen: real\\X\\BB-B", one)
        self.assertIn("1 account(s)", one)
        self.assertNotIn("real\\X\\AA-A", one)
        part = self.trade_cost_text("--group-contains", "aa-a")                           # part of the name, case does not matter
        self.assertIn("Groups: 1 chosen: real\\X\\AA-A", part)
        self.assertNotIn("real\\X\\BB-B", part)
        both = self.trade_cost_text("--group-contains", "real\\X")
        self.assertIn("2 chosen", both)
        with self.assertRaises(CommandError):
            self.trade_cost_text("--group", "no-such-group")

    def test_the_trade_costs_page_shows_where_the_b_book_money_is(self):
        self.trade_cost_deals()
        r = self.client.get(reverse("trade_costs"), self.dates())
        books = {b["book"]: b for b in r.context["data"]["books"]}
        b = books["B"]                                                    # 60001 is B-book: profit 120 and 200, commission -3
        self.assertEqual((b["gross"], b["swap"], b["commission"], b["fees"], b["net"]), (320.0, 0.0, -3.0, 0.0, 317.0))
        self.assertEqual((b["accounts"], b["closing"]), (1, 2))
        self.assertEqual(books["A"]["net"], -50.0)                        # 60002 is A-book: one closed trade of -50
        for text in ("B-book: the broker", "Where the money is, by book", "booked by MT5", "calculated", "Kept vs LP (A-book only)",
                     "−$317.00", "Read from MT5 at", "nothing is sampled, extrapolated or estimated", "Read from MT5 again now"):
            self.assertContains(r, text)
        self.assertContains(r, "$320.00")                                 # to the cent

    def test_read_from_mt5_again_bypasses_the_five_minute_copy(self):
        self.trade_cost_deals()
        url = reverse("trade_costs")
        first = self.client.get(url, self.dates())
        before = {b["book"]: b["gross"] for b in first.context["data"]["books"]}["B"]
        _FAKE_ACCOUNTS[60001]["deals"].append(DealInfo(ticket=399, time=int(time.time()) - 60, action=1, entry=1, symbol="EURUSD", volume_lots=1.0,
                                                       price=1.1, profit=1000.0, swap=0.0, commission=0.0, comment=""))
        again = self.client.get(url, self.dates())
        self.assertEqual({b["book"]: b["gross"] for b in again.context["data"]["books"]}["B"], before)             # the copy from a moment ago
        fresh = self.client.get(url, {**self.dates(), "refresh": "1"})
        self.assertEqual({b["book"]: b["gross"] for b in fresh.context["data"]["books"]}["B"], before + 1000.0)    # read again from MT5

    def test_dollars_to_the_cent_and_the_opposite_sign(self):
        from trading.templatetags.dict_extras import negate, usd2
        self.assertEqual([usd2(x) for x in (-1234.5, 0, 317, 0.004, -0.005)], ["−$1,234.50", "$0.00", "$317.00", "$0.00", "−$0.01"])
        self.assertEqual(negate(317.0), -317.0)

    def test_the_trade_costs_page_is_group_by_group_with_a_button_for_each_group(self):
        self.trade_cost_deals()
        url = reverse("trade_costs")
        r = self.client.get(url, self.dates())
        groups = {g["group"]: g for g in r.context["data"]["groups"]}
        self.assertEqual(set(groups), {r"real\X\BB-B", r"real\X\AA-A"})
        b = groups[r"real\X\BB-B"]
        self.assertEqual((b["accounts"], b["book"], b["gross"], b["commission"], b["net"]), (1, "B", 320.0, -3.0, 317.0))
        self.assertEqual((groups[r"real\X\AA-A"]["book"], groups[r"real\X\AA-A"]["net"]), ("A", -50.0))
        self.assertEqual(r.context["group_choices"], [(r"real\X\AA-A", 1), (r"real\X\BB-B", 1)])
        for text in ("Group by group", "Show only this group", 'name="group"', "All groups (2)", "%5CX%5CBB-B"):
            self.assertContains(r, text)
        # the button: only that group, the tiles, the book table and the symbols follow it
        only = self.client.get(url, {**self.dates(), "group": r"real\X\AA-A"})
        self.assertEqual(only.context["group"], r"real\X\AA-A")
        self.assertEqual([g["group"] for g in only.context["data"]["groups"]], [r"real\X\AA-A"])
        self.assertEqual(only.context["data"]["accounts"], 1)
        self.assertEqual({bk["book"]: bk["net"] for bk in only.context["data"]["books"]}["B"], 0.0)       # the B-book group is out of this view
        self.assertContains(only, "Showing only the group")
        self.assertContains(only, "Show all groups")
        self.assertContains(only, 'value="real\\X\\AA-A" checked')
        # a group that does not exist (or is not among the ticked account types) is dropped
        wrong = self.client.get(url, {**self.dates(), "group": "nothing"})
        self.assertEqual(wrong.context["group"], "")
        self.assertEqual(len(wrong.context["data"]["groups"]), 2)


    def test_a_symbol_without_money_data_shows_a_dash_and_its_worst_fill_by_points(self):
        now = int(time.time())
        _FAKE_ACCOUNTS[60001]["deals"] += [
            DealInfo(ticket=401, time=now - 300, action=0, entry=0, symbol="BTCUSD", volume_lots=1.0, price=65100.0, profit=0.0, swap=0.0, commission=0.0,
                     comment="", market_bid=65000.0, market_ask=65020.0, digits=2),                                              # 8,000 points above the ask, no tick or contract data
            DealInfo(ticket=402, time=now - 200, action=0, entry=0, symbol="EURUSD", volume_lots=2.0, price=1.10025, profit=0.0, swap=0.0, commission=0.0,
                     comment="", market_bid=1.10000, market_ask=1.10020, digits=5, contract_size=100000.0, rate_profit=1.0),    # forex style: money from the contract size
            DealInfo(ticket=403, time=now - 100, action=1, entry=1, symbol="EURUSD", volume_lots=2.0, price=1.10100, profit=200.0, swap=0.0, commission=0.0,
                     comment="", market_bid=1.10090, market_ask=1.10110, digits=5, contract_size=100000.0, rate_profit=1.0, price_position=1.10000)]
        cache.clear()
        r = self.client.get(reverse("trade_costs"), self.dates())
        data = r.context["data"]
        self.assertTrue(r.context["trusted"])                                          # the contract-size formula reproduced MT5's 200
        per = {x["symbol"]: x for x in data["symbols"]}
        self.assertIsNone(per["BTCUSD"]["spread_usd"])
        self.assertAlmostEqual(per["EURUSD"]["spread_usd"], 40.0, places=2)             # two quoted forex trades x $20
        self.assertEqual(data["no_money_symbols"], ["BTCUSD"])
        self.assertEqual([w["ticket"] for w in data["worst_no_money"]], [401])
        for text in ("a dash means MT5 gave no tick or contract data", "Worst fills on symbols with no dollar value", "contract size and currency rate"):
            self.assertContains(r, text)


    def test_trade_costs_can_select_every_group_whose_name_contains_the_typed_text(self):
        self.trade_cost_deals()
        url = reverse("trade_costs")
        both = self.client.get(url, {**self.dates(), "group": "~REAL"})                       # typed "real": case does not matter
        self.assertEqual(both.context["group_pattern"], "REAL")
        self.assertEqual(both.context["group_matches"], 2)
        self.assertEqual({g["group"] for g in both.context["data"]["groups"]}, {r"real\X\BB-B", r"real\X\AA-A"})
        self.assertEqual(both.context["data"]["accounts"], 2)
        for text in ("Showing <strong>2 groups</strong> whose name contains",):
            self.assertContains(both, text)
        one = self.client.get(url, {**self.dates(), "group": "~aa-"})
        self.assertEqual({g["group"] for g in one.context["data"]["groups"]}, {r"real\X\AA-A"})
        self.assertEqual(one.context["group_matches"], 1)
        self.assertContains(one, "Showing <strong>1 group</strong>")
        # nothing matches: the choice is dropped and everything is shown
        none = self.client.get(url, {**self.dates(), "group": "~zzz"})
        self.assertEqual((none.context["group"], none.context["group_pattern"]), ("", ""))
        self.assertEqual(len(none.context["data"]["groups"]), 2)
        # the exact group still works, and the other pages' script file is the one with the new choice
        exact = self.client.get(url, {**self.dates(), "group": r"real\X\BB-B"})
        self.assertEqual(exact.context["group_pattern"], "")
        self.assertContains(self.client.get(reverse("dashboard")), "searchselect.js?v=2")


    def test_the_group_list_has_every_group_on_the_server_also_those_with_no_accounts(self):
        empty = MT5Group.objects.create(name=r"real\X\EMPTY-A", currency="USD", present_in_last_import=True, account_count=0)
        GroupMapping.objects.create(group=empty, kind="live", book="A")
        demo = MT5Group.objects.create(name=r"demo\Z\DEMO1", currency="USD", present_in_last_import=True, account_count=0)
        GroupMapping.objects.create(group=demo, kind="demo")
        gone = MT5Group.objects.create(name=r"real\X\GONE-B", currency="USD", present_in_last_import=False, account_count=0)    # no longer on the server
        GroupMapping.objects.create(group=gone, kind="live", book="B")
        url = reverse("trade_costs")
        r = self.client.get(url, self.dates())
        names = dict(r.context["group_choices"])
        self.assertEqual(names[r"real\X\EMPTY-A"], 0)                                   # a real group with no accounts is listed, with 0
        self.assertEqual((names[r"real\X\AA-A"], names[r"real\X\BB-B"]), (1, 1))
        self.assertNotIn(r"demo\Z\DEMO1", names)                                        # a demo group is not among the real ones
        self.assertNotIn(r"real\X\GONE-B", names)                                       # and a group that left the server is not shown
        self.assertContains(r, 'value="real\\X\\EMPTY-A"')                                  # a tick box for it, with (0) accounts
        self.assertEqual(len(r.context["data"]["groups"]), 2)                            # nothing selected: only groups with accounts in the table
        # with Demo ticked too, the demo group is listed
        withdemo = self.client.get(url, {**self.dates(), "type": ["real", "demo"]})
        self.assertIn(r"demo\Z\DEMO1", dict(withdemo.context["group_choices"]))
        # choosing the empty group, or a text that only it matches, gives a page with that group's row at zero
        one = self.client.get(url, {**self.dates(), "group": r"real\X\EMPTY-A"})
        self.assertEqual(one.status_code, 200)
        self.assertEqual([(g["group"], g["accounts"], g["deals"], g["book"]) for g in one.context["data"]["groups"]], [(r"real\X\EMPTY-A", 0, 0, "A")])
        pat = self.client.get(url, {**self.dates(), "group": "~empty"})
        self.assertEqual((pat.context["group_pattern"], pat.context["group_matches"]), ("empty", 1))
        self.assertEqual([g["group"] for g in pat.context["data"]["groups"]], [r"real\X\EMPTY-A"])
        # a text matching both live groups with accounts and the empty one counts all of them
        allx = self.client.get(url, {**self.dates(), "group": "~real"})
        self.assertEqual(allx.context["group_matches"], 3)


    def test_trade_costs_has_a_tick_box_for_every_group_and_fetches_the_ticked_ones(self):
        self.trade_cost_deals()
        url = reverse("trade_costs")
        page = self.client.get(url, self.dates())
        for text in ('id="gpick-btn"', "Tick all shown", "Untick all shown", "Clear all ticks", "Show the ticked groups", "Nothing ticked means every group",
                     'type="checkbox" name="group" value="real\\X\\AA-A"', 'type="checkbox" name="group" value="real\\X\\BB-B"', "All groups (2)"):
            self.assertContains(page, text)
        self.assertNotContains(page, 'name="group" value="real\\X\\AA-A" checked')                        # nothing ticked: every group
        # two ticked groups are fetched together, and their boxes stay ticked
        both = self.client.get(url, {**self.dates(), "group": [r"real\X\AA-A", r"real\X\BB-B"]})
        self.assertEqual(both.context["selected"], [r"real\X\AA-A", r"real\X\BB-B"])
        self.assertEqual(both.context["data"]["accounts"], 2)
        for text in ("Showing the <strong>2 groups</strong> you ticked", "2 groups ticked", 'name="group" value="real\\X\\AA-A" checked', 'name="group" value="real\\X\\BB-B" checked'):
            self.assertContains(both, text)
        # one ticked group is the single-group view
        one = self.client.get(url, {**self.dates(), "group": [r"real\X\BB-B"]})
        self.assertEqual((one.context["selected"], one.context["data"]["accounts"]), ([r"real\X\BB-B"], 1))
        self.assertEqual({b["book"]: b["net"] for b in one.context["data"]["books"]}["B"], 317.0)
        self.assertNotContains(one, 'name="group" value="real\\X\\AA-A" checked')
        # names that do not exist are ignored; nothing valid ticked means every group
        wrong = self.client.get(url, {**self.dates(), "group": ["nothing", "also not"]})
        self.assertEqual((wrong.context["selected"], wrong.context["data"]["accounts"]), ([], 2))
        # a ticked text pattern still works together with exact names
        mixed = self.client.get(url, {**self.dates(), "group": ["~aa-", r"real\X\BB-B"]})
        self.assertEqual(mixed.context["selected"], [r"real\X\AA-A", r"real\X\BB-B"])

    def test_a_long_tick_list_fits_in_the_address_and_the_copy_is_kept_per_selection(self):
        self.trade_cost_deals()
        url = reverse("trade_costs")
        many = [f"real{chr(92)}Y{chr(92)}GROUP-{i:03d}-A" for i in range(300)]                          # 300 names that are not groups: ignored, no failure
        r = self.client.get(url, {**self.dates(), "group": many + [r"real\X\AA-A"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["selected"], [r"real\X\AA-A"])
        a = self.client.get(url, {**self.dates(), "group": [r"real\X\AA-A"]})
        b = self.client.get(url, {**self.dates(), "group": [r"real\X\BB-B"]})
        self.assertEqual(a.context["data"]["accounts"], 1)
        self.assertNotEqual(a.context["data"]["groups"][0]["group"], b.context["data"]["groups"][0]["group"])      # not the same cached answer
