"""End to end: one set of client accounts and LP (coverage) accounts is entered as data, and every page that shows LP money is opened for several date ranges.
Every figure must be the same on every page that shows it: the LP statement (from stored deals), the old LP page, the box on All MT5 accounts, the group tables and the
Bridge page. Nothing may be mismatched, a line that cannot be read says NOT READ, and nothing is zero by accident. MT5 is a fake terminal: read only."""

import calendar
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.tests import make_owner
from clients.tests.test_books_reconcile import DAY, trade
from clients.tests.test_settlement_left_out import make
from mt5 import coverage_eod, lp_statement
from mt5.manager_service import _FAKE_ACCOUNTS
from mt5.models import GroupMapping, LPSnapshot, MT5Group

TODAY = date.fromisoformat(DAY)
ENV = {"COVERAGE_1_NAME": "PXM", "COVERAGE_1_SERVER": "PXM-Live", "COVERAGE_1_LOGIN": "5001", "COVERAGE_1_INVESTOR_PASSWORD": "s3cretPW!",
       "COVERAGE_2_NAME": "LMX", "COVERAGE_2_SERVER": "LMX-Live", "COVERAGE_2_LOGIN": "5002", "COVERAGE_2_INVESTOR_PASSWORD": "otherSecret9",
       "COVERAGE_3_NAME": "VOG", "COVERAGE_3_SERVER": "VOG-Live", "COVERAGE_3_LOGIN": "5003", "COVERAGE_3_INVESTOR_PASSWORD": "thirdSecret7",
       "COVERAGE_4_NAME": "SGX", "COVERAGE_4_SERVER": "SGX-Live", "COVERAGE_4_LOGIN": "5004", "COVERAGE_4_INVESTOR_PASSWORD": "fourthSecret5",
       "COVERAGE_4_OPENING": f"{TODAY - timedelta(days=6)}:400",
       "COVERAGE_TERMINAL_PATH": "C:\\MT5\\terminal64.exe"}


def at(day: date, hour=12):
    return calendar.timegm(datetime(day.year, day.month, day.day, hour).timetuple())


def d(ticket, day, kind=1, volume=1.0, profit=0.0, swap=0.0, commission=0.0, fee=0.0, ext=""):
    return NS(ticket=ticket, position_id=ticket, time=at(day), type=kind, symbol="EURUSD", volume=volume, price=1.1, profit=profit, swap=swap, commission=commission, fee=fee,
              comment="", external_id=ext)


class LPTerminal:
    """The MetaTrader5 module with four accounts: 5003 refuses the login."""

    BALANCE = {5001: 25000.0, 5002: 8000.0, 5003: 1.0, 5004: 12000.0}

    def __init__(self):
        y = TODAY - timedelta(days=1)
        old = TODAY - timedelta(days=4)
        self.deals = {
            5001: [d(1, old, profit=-120.0, swap=-4.0, commission=-9.0), d(2, y, profit=75.5, swap=-2.25, commission=-6.5), d(3, TODAY, profit=-30.0, commission=-3.0, swap=1.0),
                   d(4, old, kind=2, profit=10000.0), d(5, y, kind=2, profit=-500.0)],
            5002: [d(11, y, profit=210.0, commission=-12.0, fee=-0.5), d(12, TODAY, profit=-15.0, swap=3.0, commission=-1.0), d(13, TODAY - timedelta(days=9), profit=5.0),
                   d(14, y, profit=0.004), d(15, y, profit=0.004), d(16, TODAY, profit=-0.003, swap=0.004)],         # fractions of a cent: every page books them in cents, as MT5 does
            5003: [d(21, y, profit=1.0)],
            5004: [d(31, TODAY - timedelta(days=8), profit=999.0), d(32, old, profit=-80.0, commission=-5.0), d(33, TODAY, profit=40.0, swap=-1.0, commission=-2.0), d(34, y, kind=4, profit=-3.0)],
        }
        self.current = None

    def initialize(self, **kw):
        return True

    def shutdown(self):
        pass

    def last_error(self):
        return (-6, "Authorization failed")

    def login(self, login, password, server):
        self.current = login
        return login != 5003

    def account_info(self):
        return NS(login=self.current, server="x", currency="USD", balance=self.BALANCE[self.current], equity=self.BALANCE[self.current] + 10, profit=10.0, credit=0.0, margin=0.0,
                  trade_allowed=False)

    def positions_get(self):
        return []

    def symbols_get(self):
        return ()

    def history_deals_get(self, a, b):
        return list(self.deals[self.current])


def money(x) -> str:
    return f"{x:,.2f}"


@override_settings(CRM_MT5_FAKE="1")
class EndToEnd(TestCase):
    def setUp(self):
        cache.clear()
        saved = dict(_FAKE_ACCOUNTS)
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patcher in (override_settings(COVERAGE_EOD_DIR=tmp.name), mock.patch.dict("os.environ", ENV, clear=False)):
            patcher.enable() if hasattr(patcher, "enable") else patcher.start()
            self.addCleanup(patcher.disable if hasattr(patcher, "disable") else patcher.stop)
        names = {}
        for key, name, book in (("a", "real\\E\\E-A\\E-USD-A", "A"), ("b", "real\\E\\E-B\\E-USD-B", "B"), ("m", "real\\E\\E-M\\E-USD-M", "mixed")):
            g = MT5Group.objects.create(name=name, currency="USD")
            m, _ = GroupMapping.objects.get_or_create(group=g)
            m.kind, m.book = "live", book
            m.save()
            names[key] = name
        make(881301, names["a"], 5000.0, [trade(1, 120.0, -3.0, -4.0, lp=True), trade(2, -45.0, -1.0, -2.0, lp=True)])
        make(881302, names["b"], 3000.0, [trade(3, 60.0, -1.5, -2.5)])
        make(881303, names["m"], 4000.0, [trade(4, -20.0, -0.5, -1.0, lp=True), trade(5, 35.0, -0.5, -1.0)])
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        self.term = LPTerminal()
        self.ranges = [(TODAY, TODAY), (TODAY - timedelta(days=1), TODAY), (TODAY - timedelta(days=6), TODAY), (TODAY - timedelta(days=10), TODAY - timedelta(days=2)),
                       (TODAY - timedelta(days=10), TODAY - timedelta(days=7))]

    def snapshot(self, start, end, environ=None):
        return lp_statement.take(start, end, api=self.term, environ=environ or ENV, client_reader=lambda a, b: (None, "no client deals in this test"), tp_reader=lambda a, b: (None, ""))

    def old_rows(self, start, end):
        res = coverage_eod.period_figures(start, end, api=self.term, environ=ENV, refresh=True)
        return {r["login"]: r for r in res["rows"]}, res

    def test_every_page_shows_the_same_figures_for_every_range(self):
        for start, end in self.ranges:
            label = f"{start} to {end}"
            snap = self.snapshot(start, end)
            old, old_res = self.old_rows(start, end)
            st = lp_statement.statement(snap)
            q = {"from": str(start), "to": str(end)}
            statement_page = self.client.get(reverse("lp_statement"), q)
            eod_page = self.client.get(reverse("lp_eod"), q)
            accounts_page = self.client.get(reverse("staff_mt5_users"), {**q, "type": "real"})
            for page in (statement_page, eod_page, accounts_page):
                self.assertEqual(page.status_code, 200, label)
            if 2 <= (end - start).days + 1 <= 7 and eod_page.context['each_day']['lines']:
                self.assertContains(eod_page, 'id="lp-days"', msg_prefix=label)                 # a few days: one equity column per day
            self.assertContains(eod_page, 'id="lp-glance"', msg_prefix=label)                 # the box with every LP at a glance
            self.assertEqual(sorted(l["name"] for l in eod_page.context["by_lp"]["lines"]), sorted({r["name"] for r in eod_page.context["res"]["rows"] if r["ok"]}), label)
            # 1. the statement is internally consistent
            self.assertTrue(st["check"]["ok"], label)
            self.assertEqual(st["balances"]["gap"], 0, label)
            self.assertEqual([lp["name"] for lp in st["not_read"]], ["VOG"], label)
            ok = [lp for lp in st["lps"] if lp["ok"]]
            self.assertEqual(len(ok), 3, label)
            # 2. every LP: the statement, the old LP page and the box on All MT5 accounts say the same, and the number is on the page
            box = {r["login"]: r for r in (accounts_page.context["lp_costs"] or {"rows": []})["rows"]}
            html = accounts_page.content.decode()
            for login in box:                                               # a stable key per line: the live refresh must not move the total line (it did when a line was drawn again)
                self.assertIn(f'<tr data-key="cov-{login}">', html, label)
            self.assertLess(html.rindex('data-key="cov-'), html.index('id="lp-costs-total"'), label)
            for lp in ok:
                o = old[lp["login"]]
                b = lp["balances"]
                tol = Decimal("0")                                          # to the cent: no rounding difference is allowed
                self.assertLessEqual(abs(lp["total"]["net"] - Decimal(str(o["net_result"]))), tol, (label, lp["name"], "net"))
                self.assertLessEqual(abs(lp["total"]["profit"] - Decimal(str(o["gross_profit"]))), tol, (label, lp["name"], "profit"))
                self.assertLessEqual(abs(lp["total"]["swap"] - Decimal(str(o["swap"]))), tol, (label, lp["name"], "swap"))
                self.assertLessEqual(abs(lp["total"]["commission"] - Decimal(str(o["commission"]))), tol, (label, lp["name"], "commission"))
                self.assertLessEqual(abs(b["opening"] - Decimal(str(o["opening_balance"]))), tol, (label, lp["name"], "opening", b["opening"], o["opening_balance"]))
                self.assertLessEqual(abs(b["closing"] - Decimal(str(o["closing_balance"]))), tol, (label, lp["name"], "closing"))
                self.assertLessEqual(abs(b["deposits"] - Decimal(str(o["deposits"]))), tol, (label, lp["name"], "deposits"))
                self.assertLessEqual(abs(b["withdrawals"] - Decimal(str(o["withdrawals"]))), tol, (label, lp["name"], "withdrawals"))
                self.assertEqual(b["gap"], 0, (label, lp["name"]))
                self.assertIn(money(b["opening"]), statement_page.content.decode(), (label, lp["name"], "opening on the statement page"))
                self.assertIn(money(b["closing"]), statement_page.content.decode(), (label, lp["name"], "closing on the statement page"))
                self.assertIn(money(lp["total"]["net"]), statement_page.content.decode(), (label, lp["name"], "net on the statement page"))
                self.assertIn(money(o["opening_balance"]), eod_page.content.decode(), (label, lp["name"], "opening on the old LP page"))
                x = box[lp["login"]]
                self.assertEqual((x["opening_balance"], x["closing_balance"], x["net_result"], x["gap"]), (o["opening_balance"], o["closing_balance"], o["net_result"], 0.0), (label, lp["name"], "box"))
                self.assertIn(money(x["opening_balance"]), accounts_page.content.decode(), (label, lp["name"], "opening in the box"))
            # 3. totals: the rows added up are the total on every page
            self.assertEqual(sum((lp["total"]["net"] for lp in ok), Decimal("0")), st["grand"]["net"], label)
            self.assertLessEqual(abs(st["grand"]["net"] - Decimal(str(old_res["totals"]["net_result"]))), Decimal("0.03"), label)
            self.assertLessEqual(abs(st["balances"]["opening"] - Decimal(str(old_res["totals"]["opening_balance"]))), Decimal("0.03"), label)
            self.assertLessEqual(abs(st["balances"]["closing"] - Decimal(str(old_res["totals"]["closing_balance"]))), Decimal("0.03"), label)
            # 4. the line that cannot be read is NOT READ on every page and is in no total
            self.assertContains(statement_page, "NOT READ")
            self.assertContains(eod_page, "NOT READ")
            self.assertEqual(accounts_page.context["lp_costs"]["totals"]["accounts"], 3, label)
            self.assertEqual(accounts_page.context["lp_costs"]["totals"]["not_read"], 1, label)
            self.assertContains(accounts_page, "adds up for every account")
            for secret in ("s3cretPW!", "otherSecret9", "thirdSecret7", "fourthSecret5"):
                for page in (statement_page, eod_page, accounts_page):
                    self.assertNotContains(page, secret)

    def test_the_opening_set_in_env_follows_the_dates_you_pick(self):
        """SGX has COVERAGE_4_OPENING = 400 on the day six days ago. A range that starts that day, or before it, opens at 400 and counts from that day; a range that starts
        later opens at 400 plus what the account moved between that day and the start (-85.00 on the 4th day back, -3.00 yesterday); a range that ends before that
        day is not changed."""
        expected = {(TODAY, TODAY): Decimal("312.00"), (TODAY - timedelta(days=1), TODAY): Decimal("315.00"), (TODAY - timedelta(days=6), TODAY): Decimal("400.00"),
                    (TODAY - timedelta(days=10), TODAY - timedelta(days=2)): Decimal("400.00")}
        for (start, end), applied in zip(self.ranges, (True, True, True, True, False)):
            snap = self.snapshot(start, end)
            b = {lp["name"]: lp["balances"] for lp in lp_statement.statement(snap)["lps"] if lp["ok"]}["SGX"]
            self.assertEqual(b["opening_set"]["applied"], applied, (start, end))
            self.assertEqual(b["gap"], 0, (start, end))
            if applied:
                self.assertEqual(b["opening"], expected[(start, end)], (start, end))
            else:
                self.assertEqual(b["excluded"], 0)

    def test_an_opening_with_a_time_makes_the_first_deposit_the_opening(self):
        """PXM got its 10,000.00 funding at 12:00 four days ago, with a trade in the same minute. Setting the opening to 10,000.00 after that minute: the funding is
        the start balance, not a deposit on top of it; everything after it is counted; the check still adds up."""
        env = {**ENV, "COVERAGE_1_OPENING": f"{TODAY - timedelta(days=4)} 12:00:10000"}
        for start, end in ((TODAY - timedelta(days=30), TODAY), (TODAY - timedelta(days=4), TODAY), (TODAY - timedelta(days=2), TODAY)):
            st = lp_statement.statement(self.snapshot(start, end, environ=env))
            b = {lp["name"]: lp["balances"] for lp in st["lps"] if lp["ok"]}["PXM"]
            self.assertEqual(b["gap"], 0, (start, end))
            self.assertEqual(b["withdrawals"], Decimal("500.00"), (start, end))
            if start < TODAY - timedelta(days=3):
                self.assertEqual((b["opening"], b["deposits"]), (Decimal("10000.00"), Decimal("0.00")), (start, end))
            self.assertEqual(b["opening_set"]["day"], f"{TODAY - timedelta(days=4)} 12:00")
            self.assertEqual(b["closing"], Decimal("25000.00") + b["excluded"] * -1, (start, end))
        page = self.client.get(reverse("lp_statement"), {"from": str(TODAY - timedelta(days=30)), "to": str(TODAY)})
        self.assertContains(page, "counted from")

    def test_the_client_side_pages_add_up_to_each_other(self):
        for start, end in self.ranges[:3]:
            q = {"from": str(start), "to": str(end), "type": "real"}
            page = self.client.get(reverse("staff_mt5_users"), q)
            money_ = page.context["money"]
            self.assertAlmostEqual(money_["a"]["net"] + money_["b"]["net"], money_["combined"], places=2, msg=(start, end))
            grouped = self.client.get(reverse("staff_mt5_users"), {**q, "by": "group"})
            sums = grouped.context["group_sums"]
            self.assertAlmostEqual(sums["a_result"], money_["a"]["net"], places=2, msg=(start, end, "A-book result by group"))
            self.assertAlmostEqual(sums["b_result"], money_["b"]["net"], places=2, msg=(start, end, "B-book result by group"))
            bridge = self.client.get(reverse("bridge_status"), {"from": str(start), "to": str(end)})
            f = bridge.context["figures"]
            self.assertEqual(round(sum(g["lots"] for g in f["groups"]), 2), round(f["lots"], 2), (start, end))
            self.assertAlmostEqual(sum(g["a"]["lots"] for g in f["groups"]), f["a"]["lots"], places=6, msg=(start, end))
            self.assertAlmostEqual(sum(g["b"]["gross"] for g in f["groups"]), f["b"]["gross"], places=6, msg=(start, end))
