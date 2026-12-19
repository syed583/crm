"""The LP statement: deals of the coverage accounts stored under a snapshot, the same figures on every refresh until a new snapshot is taken, totals that agree,
and a deal with swap and commission read the right way round. MT5 is a fake terminal; nothing real is touched."""

import calendar
from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace as NS
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from clients.tests import make_owner
from mt5 import coverage_eod, lp_statement
from mt5.models import LPDeal, LPSnapshot

ENV = {"COVERAGE_1_NAME": "PXM", "COVERAGE_1_SERVER": "PXM-Live", "COVERAGE_1_LOGIN": "5001", "COVERAGE_1_INVESTOR_PASSWORD": "s3cretPW!",
       "COVERAGE_2_NAME": "LMX", "COVERAGE_2_SERVER": "LMX-Live", "COVERAGE_2_LOGIN": "5002", "COVERAGE_2_INVESTOR_PASSWORD": "otherSecret9",
       "COVERAGE_3_NAME": "VOG", "COVERAGE_3_SERVER": "VOG-Live", "COVERAGE_3_LOGIN": "5003", "COVERAGE_3_INVESTOR_PASSWORD": "thirdSecret7",
       "COVERAGE_TERMINAL_PATH": "C:\\MT5\\terminal64.exe"}
START, END = date(2026, 12, 14), date(2026, 12, 17)


def t(day, hour=12):
    return calendar.timegm(datetime(2026, 12, day, hour).timetuple())          # server-clock seconds, like deal.time


def deal(ticket, day, kind=1, volume=1.0, profit=0.0, swap=0.0, commission=0.0, fee=0.0, comment="", external_id=""):
    return NS(ticket=ticket, position_id=ticket, time=t(day), type=kind, symbol="EURUSD", volume=volume, price=1.1, profit=profit, swap=swap, commission=commission,
              fee=fee, comment=comment, external_id=external_id)


class FakeTerminal:
    """Just enough of the MetaTrader5 module: three accounts, the third one refuses the login."""

    def __init__(self, deals):
        self.deals, self.current, self.calls = deals, None, []

    def initialize(self, **kw):
        return True

    def shutdown(self):
        pass

    def last_error(self):
        return (-6, "Authorization failed")

    def login(self, login, password, server):
        self.current = login
        self.calls.append(("login", login))
        return login != 5003

    def account_info(self):
        return NS(login=self.current, server="x", currency="USD", balance=1000.0, equity=1000.0, profit=0.0, credit=0.0, margin=0.0, trade_allowed=False)

    def symbols_get(self):
        return ()

    def history_deals_get(self, a, b):
        self.calls.append(("history", a, b))
        return list(self.deals[self.current])


def clients_deals(*rows):
    """The clients' deals as the manager API gives them: (ticket, login, external_id, commission, swap)."""
    return [NS(ticket=tk, login=lg, external_id=ext, commission=c, swap=s, action=0) for tk, lg, ext, c, s in rows]


def terminal():
    return FakeTerminal({
        5001: [deal(101, 14, profit=-50.0, swap=-2.0, commission=-7.0, volume=2.0, external_id="C1"), deal(102, 15, profit=30.0, swap=-1.0, commission=-3.5, volume=1.0, external_id="C2"),
               deal(103, 15, kind=2, profit=5000.0), deal(104, 13, profit=999.0, commission=-9.0),                     # a deposit, and a deal the day before the range
               deal(106, 18, profit=100.0)],                                                                            # a deal after the range: only moves the balance back
        5002: [deal(201, 16, profit=12.0, swap=0.5, commission=-1.0, fee=-0.25, volume=0.5, external_id="C3")],
        5003: [deal(301, 15, profit=1.0)],
    })


def owner_client(testcase):
    testcase.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))


def take(term=None, reader=None, tp=None, start=START, end=END, environ=ENV):
    reader = reader or (lambda s, e: (clients_deals((9001, 70001, "C1", -9.0, -3.0), (9002, 70002, "C2", -5.0, -2.0), (9003, 70003, "C3", -1.5, 0.0)), ""))
    return lp_statement.take(start, end, api=term or terminal(), environ=environ, client_reader=reader, tp_reader=tp or (lambda a, b: (None, "")), now=datetime(2026, 12, 18, 9, 30, 5, tzinfo=timezone.utc))


class Fetching(TestCase):
    def test_the_deals_of_every_account_are_stored_and_a_refused_login_is_not_read(self):
        snap = take()
        self.assertEqual(LPDeal.objects.filter(snapshot=snap, coverage_n=1).count(), 3)           # the deal of 13 Dec is outside the days
        self.assertEqual(LPDeal.objects.filter(snapshot=snap, coverage_n=2).count(), 1)
        self.assertEqual(LPDeal.objects.filter(snapshot=snap, coverage_n=3).count(), 0)
        bad = [a for a in snap.accounts if a["n"] == 3][0]
        self.assertFalse(bad["ok"])
        self.assertIn("Login refused", bad["error"])
        first = LPDeal.objects.get(snapshot=snap, ticket=101)
        self.assertEqual((first.coverage_login, first.day, first.direction, first.volume, first.profit, first.swap, first.commission, first.fee),
                         (5001, date(2026, 12, 14), "sell", 2.0, Decimal("-50.00"), Decimal("-2.00"), Decimal("-7.00"), Decimal("0.00")))

    def test_no_password_is_stored_or_shown(self):
        snap = take()
        owner_client(self)
        page = self.client.get(reverse("lp_statement"), {"from": "2026-12-14", "to": "2026-12-17"})
        for secret in ("s3cretPW!", "otherSecret9", "thirdSecret7"):
            self.assertNotContains(page, secret)
            self.assertNotIn(secret, str(snap.accounts))
            self.assertNotIn(secret, str(snap.client_match))


class Balances(TestCase):
    """The balance at the start and at the end of the days you pick, from the balance now and the same deals: it adds up for every range."""

    def figures(self, **kw):
        st = lp_statement.statement(take(**kw))
        return st, {lp["name"]: lp["balances"] for lp in st["lps"] if lp["ok"]}

    def test_opening_and_closing_for_the_days_and_the_check_adds_up(self):
        st, b = self.figures()
        # PXM: balance now 1000; the 18 Dec deal (+100) is after the days, so the balance at the end is 900; the days moved -59.00 + 25.50 + 5000 = 4966.50
        self.assertEqual((b["PXM"]["closing"], b["PXM"]["opening"], b["PXM"]["deposits"], b["PXM"]["withdrawals"], b["PXM"]["other"]),
                         (Decimal("900.00"), Decimal("-4066.50"), Decimal("5000.00"), Decimal("0.00"), Decimal("0.00")))
        self.assertEqual((b["LMX"]["opening"], b["LMX"]["closing"]), (Decimal("988.75"), Decimal("1000.00")))
        self.assertEqual([x["gap"] for x in b.values()], [0, 0])
        self.assertEqual(st["balances"]["opening"], Decimal("-4066.50") + Decimal("988.75"))
        self.assertEqual(st["balances"]["gap"], 0)
        self.assertTrue(st["check"]["ok"])

    def test_any_other_dates_work_the_same_way(self):
        for start, end in ((date(2026, 12, 15), date(2026, 12, 15)), (date(2026, 12, 14), date(2026, 12, 16)), (date(2026, 12, 13), date(2026, 12, 18)), (date(2026, 12, 18), date(2026, 12, 18))):
            st, b = self.figures(start=start, end=end)
            for name, x in b.items():
                self.assertEqual(x["gap"], 0, (name, start, end))
            self.assertEqual(st["balances"]["gap"], 0, (start, end))
        _, one_day = self.figures(start=date(2026, 12, 15), end=date(2026, 12, 15))
        self.assertEqual(one_day["PXM"]["closing"], Decimal("900.00") + Decimal("0.00"))          # nothing after 15 Dec except the 100.00 of 18 Dec: 1000 - 100
        self.assertEqual(one_day["PXM"]["opening"], Decimal("900.00") - (Decimal("30.00") - Decimal("1.00") - Decimal("3.50") + Decimal("5000.00")))

    def test_an_opening_set_in_env_replaces_the_one_worked_out_for_dates_from_that_day_on(self):
        env = {**ENV, "COVERAGE_1_OPENING": "2026-12-14:500"}
        st, b = self.figures(environ=env)
        self.assertEqual((b["PXM"]["opening"], b["PXM"]["excluded"], b["PXM"]["closing"], b["PXM"]["gap"]), (Decimal("500.00"), Decimal("-4566.50"), Decimal("5466.50"), 0))
        self.assertTrue(b["PXM"]["opening_set"]["applied"])
        st, starts_before = self.figures(environ=env, start=date(2026, 12, 13), end=date(2026, 12, 17))
        self.assertTrue(starts_before["PXM"]["opening_set"]["applied"])                           # dates that start before the set day start at it
        self.assertEqual((starts_before["PXM"]["opening"], starts_before["PXM"]["gap"]), (Decimal("500.00"), 0))
        st, before = self.figures(environ=env, start=date(2026, 12, 10), end=date(2026, 12, 13))
        self.assertFalse(before["PXM"]["opening_set"]["applied"])                                 # dates that end before the set day: nothing is taken off
        self.assertEqual(before["PXM"]["excluded"], 0)
        self.assertEqual(before["PXM"]["gap"], 0)

    def test_the_page_shows_the_overview_with_the_balances_and_says_when_a_snapshot_has_none(self):
        take()
        owner_client(self)
        page = self.client.get(reverse("lp_statement"), {"from": "2026-12-14", "to": "2026-12-17"})
        for text in ('id="overview"', 'id="overview-table"', 'id="overview-total"', "-4,066.50", "988.75", "adds up", "NOT READ"):
            self.assertContains(page, text)
        snap = LPSnapshot.objects.get()
        for a in snap.accounts:
            a.pop("balances", None)
        snap.save()                                                                              # a snapshot from before balances were kept
        page = self.client.get(reverse("lp_statement"), {"from": "2026-12-14", "to": "2026-12-17"})
        self.assertContains(page, "balances are not in this snapshot")
        self.assertContains(page, "Take a new snapshot.")


class StatementFigures(TestCase):
    def test_a_deal_with_swap_and_commission(self):
        """PXM sold 2 lots: the LP charged commission -7.00 and swap -2.00 on a -50.00 trade; the client was charged -9.00 and -3.00 on it."""
        st = lp_statement.statement(take())
        pxm = [lp for lp in st["lps"] if lp["name"] == "PXM"][0]
        lines = {l["label"]: l for l in pxm["lines"]}
        self.assertEqual(lines["Client trading result"]["amount"], Decimal("-20.00"))            # -50 + 30, the deposit is not trading
        self.assertEqual(lines["Commission"]["amount"], Decimal("-10.50"))
        self.assertEqual(lines["Swap"]["amount"], Decimal("-3.00"))
        self.assertEqual(lines["Net"]["amount"], Decimal("-33.50"))
        self.assertEqual(lines["Commission"]["words"], "We owe LP commission: 10.50")
        self.assertEqual(lines["Swap"]["words"], "We owe LP swap: 3.00")
        self.assertEqual(lines["Net"]["words"], "We owe LP net: 33.50")
        self.assertIn("coverage account PXM (5001)", lines["Commission"]["why"])
        self.assertIn("14 Dec to 17 Dec 2026", lines["Commission"]["why"])
        # markup: what the clients paid minus what the LP charged us, commission (-7 vs -9, -3.5 vs -5) and swap (-2 vs -3, -1 vs -2)
        self.assertEqual(lines["Our markup"]["amount"], Decimal("5.50"))                         # commission (-10.50 at the LP vs -14.00 charged) 3.50 + swap (-3.00 vs -5.00) 2.00
        self.assertEqual(pxm["rows"][0]["client_login"], 70001)

    def test_a_positive_swap_is_the_lp_owing_us(self):
        st = lp_statement.statement(take())
        lmx = [lp for lp in st["lps"] if lp["name"] == "LMX"][0]
        lines = {l["label"]: l for l in lmx["lines"]}
        self.assertEqual(lines["Swap"]["words"], "LP owes us swap: 0.50")
        self.assertEqual(lines["Fees"]["words"], "We owe LP fees: 0.25")
        self.assertEqual(lines["Net"]["amount"], Decimal("11.25"))
        self.assertEqual(lines["Net"]["words"], "LP owes us net: 11.25")

    def test_the_markup_is_not_available_when_a_deal_is_not_matched_and_no_number_is_made_up(self):
        st = lp_statement.statement(take(reader=lambda s, e: (None, "The clients' deals could not be read (ManagerServiceError: down).")))
        for lp in st["lps"]:
            if lp["ok"]:
                m = [l for l in lp["lines"] if l["label"] == "Our markup"][0]
                self.assertIsNone(m["amount"])
                self.assertEqual(m["words"], "not available")
                self.assertIn("could not be matched", m["why"])
                self.assertIn("could not be read", m["why"])

    def test_totals_reconcile_rows_lps_grand_and_the_stored_deals(self):
        st = lp_statement.statement(take())
        self.assertTrue(st["check"]["ok"])
        self.assertEqual((st["check"]["difference"], st["check"]["rows_difference"], st["check"]["deals_difference"]), (0, 0, 0))
        for lp in st["lps"]:
            if lp["ok"]:
                self.assertEqual(sum((r["net"] for r in lp["rows"]), Decimal("0")), lp["total"]["net"])
                self.assertEqual(lp["check"]["difference"], 0)
        self.assertEqual(sum((lp["total"]["net"] for lp in st["lps"] if lp["ok"]), Decimal("0")), st["grand"]["net"])
        self.assertEqual(st["grand"]["net"], Decimal("-22.25"))
        self.assertEqual((st["we_pay"], st["they_pay"]), (Decimal("33.50"), Decimal("11.25")))
        # an LP that could not be read is named, with its error, and is in no total
        self.assertEqual([lp["name"] for lp in st["not_read"]], ["VOG"])
        self.assertIn("Login refused", st["not_read"][0]["error"])


class ThroughTheTradeProcessor(TestCase):
    """The LP's own reference is not the client deal's reference: the Trade Processor's row for that LP execution names the client's MT5 deal."""

    def test_an_lp_deal_is_matched_to_the_client_deal_through_the_tp_row(self):
        term = FakeTerminal({5001: [deal(101, 14, profit=-50.0, swap=-2.0, commission=-7.0, external_id="LPREF-0001"), deal(102, 15, profit=30.0, commission=-3.5, external_id="LPREF-0002")],
                             5002: [], 5003: []})
        clients = clients_deals((9001, 70001, "ZZZZZZZZZZZZZZZZ", -9.0, -3.0), (9002, 70002, "YYYYYYYYYYYYYYYY", -5.0, 0.0))
        tp = [{"ID": 1, "Login": "70001", "PlatformEntityID": 9001, "LpExecutionRef": "LPREF-0001", "Direction": "Sell"},
              {"ID": 2, "Login": "70002", "PlatformEntityID": "9002", "LpExecutionRef": "{LPREF-0002}", "Time": "2026-12-15T10:00:00"}]
        snap = take(term=term, reader=lambda s, e: (clients, ""), tp=lambda a, b: (tp, ""))
        self.assertEqual({d.ticket: (d.client_login, d.client_commission) for d in LPDeal.objects.filter(snapshot=snap)}, {101: (70001, Decimal("-9.00")), 102: (70002, Decimal("-5.00"))})
        self.assertEqual((snap.client_match["matched"], snap.client_match["trades"], snap.client_match["tp_rows"]), (2, 2, 2))
        lp = [x for x in lp_statement.statement(snap)["lps"] if x["name"] == "PXM"][0]
        markup = [l for l in lp["lines"] if l["label"] == "Our markup"][0]
        self.assertEqual(markup["amount"], Decimal("-10.50") - Decimal("-14.00") + Decimal("-2.00") - Decimal("-3.00"))     # commission 3.50 + swap 1.00

    def test_a_reference_that_is_in_no_tp_row_stays_unmatched(self):
        term = FakeTerminal({5001: [deal(101, 14, profit=-50.0, commission=-7.0, external_id="NOWHERE-1234")], 5002: [], 5003: []})
        snap = take(term=term, reader=lambda s, e: (clients_deals((9001, 70001, "ZZZZZZZZZZZZZZZZ", -9.0, 0.0)), ""),
                    tp=lambda a, b: ([{"PlatformEntityID": 9001, "LpExecutionRef": "OTHER-REF-99"}], ""))
        self.assertIsNone(LPDeal.objects.get(snapshot=snap, ticket=101).client_login)
        self.assertEqual(snap.client_match["matched"], 0)


class Page(TestCase):
    def setUp(self):
        owner_client(self)
        self.url = reverse("lp_statement")
        self.q = {"from": "2026-12-14", "to": "2026-12-17"}

    def figures(self):
        r = self.client.get(self.url, self.q)
        st = r.context["stmt"]
        return r, (st["grand"]["net"], st["we_pay"], st["they_pay"], [(lp["name"], lp["total"]["net"]) for lp in st["lps"]])

    def test_the_same_dates_give_the_same_numbers_on_every_refresh_until_a_new_snapshot_is_taken(self):
        term = terminal()
        take(term=term)
        r1, a = self.figures()
        self.assertContains(r1, "Snapshot taken at 18 Dec 2026 09:30:05")
        # MT5 gets a new deal, and the page is refreshed twice: nothing moves, and nothing asks MT5
        term.deals[5001].append(deal(105, 16, profit=-1000.0, commission=-40.0))
        calls = len(term.calls)
        _, b = self.figures()
        r3, c = self.figures()
        self.assertEqual((a, a), (b, c))
        self.assertEqual(len(term.calls), calls)
        self.assertContains(r3, "Snapshot taken at 18 Dec 2026 09:30:05")
        # a new snapshot is the only thing that changes the figures
        lp_statement.take(START, END, api=term, environ=ENV, client_reader=lambda s, e: (None, ""), tp_reader=lambda a, b: (None, ""), now=datetime(2026, 12, 18, 11, 0, 0, tzinfo=timezone.utc))
        r4, d = self.figures()
        self.assertNotEqual(a, d)
        self.assertEqual(d[0], a[0] - Decimal("1040.00"))
        self.assertContains(r4, "Snapshot taken at 18 Dec 2026 11:00:00")

    def test_pressing_the_button_only_asks_and_the_collector_does_the_reading(self):
        term = terminal()
        r = self.client.post(self.url, self.q, follow=True)
        self.assertContains(r, "A snapshot of these dates was asked for")
        self.assertEqual(LPSnapshot.objects.filter(status=LPSnapshot.REQUESTED).count(), 1)
        self.client.post(self.url, self.q)
        self.assertEqual(LPSnapshot.objects.filter(status=LPSnapshot.REQUESTED).count(), 1)       # pressed twice, asked once
        self.assertEqual(term.calls, [])
        out = lp_statement.process_requests(api=term, environ=ENV, client_reader=lambda s, e: (None, ""), tp_reader=lambda a, b: (None, ""))
        self.assertIn("1 snapshot(s) taken", out)
        self.assertEqual(LPSnapshot.objects.filter(status=LPSnapshot.REQUESTED).count(), 0)
        page = self.client.get(self.url, self.q)
        self.assertEqual(page.context["stmt"]["check"]["ok"], True)

    def test_the_page_shows_the_plain_words_the_checks_and_not_read(self):
        take()
        page = self.client.get(self.url, self.q)
        for text in ("We owe LPs: 33.50", "LPs owe us: 11.25", "Net: we pay LPs 22.25", "We owe LP commission: 10.50", "LP owes us swap: 0.50", "NOT READ", "Login refused",
                     "Check: the rows added up", "Difference (must be 0.00)", "sum of commission from the deal history, coverage account PXM (5001), 14 Dec to 17 Dec 2026"):
            self.assertContains(page, text)
        self.assertContains(page, 'id="check-row"')
        self.assertNotContains(page, "company sharing")

    def test_no_snapshot_says_so_and_never_starts_mt5(self):
        with mock.patch("mt5.coverage.fetch_deals", side_effect=AssertionError("the page must not read MT5")):
            page = self.client.get(self.url, self.q)
        self.assertContains(page, "No snapshot yet")
        self.assertIsNone(page.context["stmt"])

    def test_money_staff_only(self):
        self.client.logout()
        self.assertIn(self.client.get(self.url).status_code, (302, 403))
        self.assertEqual(LPSnapshot.objects.count(), 0)
        self.assertIn(self.client.post(self.url, self.q).status_code, (302, 403))
        self.assertEqual(LPSnapshot.objects.count(), 0)


class AgainstTheOldPage(TestCase):
    def test_totals_side_by_side_and_every_account_that_differs_listed_with_the_amount(self):
        st = lp_statement.statement(take())
        same = {"login": 5001, "ok": True, "gross_profit": -20.0, "swap": -3.0, "commission": -10.5, "fees": 0.0, "net_result": -33.5}
        off = {"login": 5002, "ok": True, "gross_profit": 12.0, "swap": 0.5, "commission": -1.0, "fees": 0.0, "net_result": 11.5}          # the old page missed the 0.25 fee
        gone = {"login": 5003, "ok": False}
        cmp = lp_statement.compare_old(st, {"rows": [same, off, gone], "totals": {"net_result": -22.0}})
        self.assertTrue(cmp["available"])
        self.assertEqual((cmp["old_total"], cmp["new_total"], cmp["difference"]), (Decimal("-22.00"), Decimal("-22.25"), Decimal("-0.25")))
        self.assertEqual([(d["login"], d["what"], d["difference"]) for d in cmp["diffs"]], [(5002, "fees", Decimal("-0.25")), (5002, "net", Decimal("-0.25"))])
        self.assertFalse(lp_statement.compare_old(st, None)["available"])
        nothing = lp_statement.compare_old(st, {"rows": [{"login": 5001, "ok": False}, {"login": 5002, "ok": False}], "totals": {"net_result": 0.0}})
        self.assertFalse(nothing["available"])                                                   # NOT READ on the old page is never compared as zero
        self.assertIn("NOT READ", nothing["why"])

    def test_the_command_prints_the_statement_and_the_check(self):
        take()
        out = StringIO()
        call_command("lp_statement", "--from", "2026-12-14", "--to", "2026-12-17", stdout=out)
        text = out.getvalue()
        self.assertIn("We owe LP net: 33.50", text)
        self.assertIn("NOT READ", text)
        self.assertIn("difference 0.00  OK", text)
        self.assertNotIn("s3cretPW!", text)

    def test_the_samples_option_shows_both_sides_without_a_password(self):
        take()
        out = StringIO()
        with mock.patch("mt5.lp_statement._read_client_deals", return_value=(clients_deals((9001, 70001, "C1", -9.0, -3.0)), "")):
            call_command("lp_statement", "--from", "2026-12-14", "--to", "2026-12-17", "--samples", stdout=out)
        text = out.getvalue()
        self.assertIn("MATCHING SAMPLES", text)
        self.assertIn("external_id 'C1'", text)
        self.assertIn("LP deals whose ticket / external id / comment is a client reference: 1 of 3", text)

    def test_the_samples_option_shows_the_a_book_tp_rows_and_how_many_lp_prices_are_found(self):
        take()
        out = StringIO()
        tp = [{"LPName": "Bbook", "BookType": 1, "LPExecutionPrice": 1.1, "PlatformEntityID": 1}, {"LPName": "PXM", "BookType": 0, "LPExecutionPrice": 1.1, "PlatformEntityID": 9001}]
        with mock.patch("mt5.lp_statement._read_client_deals", return_value=(clients_deals((9001, 70001, "C1", -9.0, -3.0)), "")), mock.patch("mt5.lp_statement._read_tp_rows", return_value=(tp, "")):
            call_command("lp_statement", "--from", "2026-12-14", "--to", "2026-12-17", "--samples", stdout=out)
        text = out.getvalue()
        self.assertIn("PXM / book 0: 1", text)
        self.assertIn("A-book TP row: LPName=PXM", text)
        self.assertIn("LP deals with a TP row at exactly the same LP price: 3 of 3 (exactly one such row: 3)", text)
        self.assertNotIn("s3cretPW!", text)
