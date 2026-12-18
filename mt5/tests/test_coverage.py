"""The LP coverage accounts of .env are read through a (here fake) MetaTrader5 terminal, read only, and a password never shows."""

import calendar
from datetime import date, datetime
from io import StringIO
from types import SimpleNamespace as NS
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase

from mt5 import coverage

ENV = {"COVERAGE_1_NAME": "PXM", "COVERAGE_1_SERVER": "PXM-Live", "COVERAGE_1_LOGIN": "5001", "COVERAGE_1_INVESTOR_PASSWORD": "s3cretPW!",
       "COVERAGE_2_SERVER": "PXM-Live", "COVERAGE_2_LOGIN": "5002",            # no password: a problem, not an account
       "COVERAGE_3_NAME": "LMX", "COVERAGE_3_SERVER": "LMX-Live", "COVERAGE_3_LOGIN": "abc", "COVERAGE_3_INVESTOR_PASSWORD": "x",
       "COVERAGE_TERMINAL_PATH": "C:\\MT5\\terminal64.exe"}


class FakeTerminal:
    """Just enough of the MetaTrader5 module."""

    def __init__(self, login_ok=True, trade_allowed=False, logged_in=5001, server="PXM-Live"):
        self.login_ok, self.trade_allowed, self.logged_in, self.server = login_ok, trade_allowed, logged_in, server
        self.calls = []

    def initialize(self, **kw):
        self.calls.append(("initialize", kw))
        return True

    def shutdown(self):
        self.calls.append(("shutdown",))

    def last_error(self):
        return (-6, "Authorization failed")

    def login(self, login, password, server):
        self.calls.append(("login", login))
        return self.login_ok

    def account_info(self):
        return NS(login=self.logged_in, server=self.server, currency="USD", balance=10000.0, equity=10250.5, profit=250.5, credit=0.0, margin=100.0, trade_allowed=self.trade_allowed)

    def positions_get(self):
        return [NS(volume=2.0, swap=-3.0, profit=100.0), NS(volume=1.5, swap=-1.25, profit=150.5)]

    def history_deals_get(self, a, b):
        self.calls.append(("history", a, b))
        t = lambda day, hh=12: calendar.timegm(datetime(2026, 12, day, hh).timetuple())          # noqa: E731  server-clock seconds, like deal.time
        return [NS(time=t(13), type=0, volume=9.0, profit=999.0, swap=0, commission=0, fee=0),                       # before the days: not counted
                NS(time=t(15), type=1, volume=1.0, profit=40.0, swap=-2.0, commission=-3.0, fee=-0.5), NS(time=t(14), type=0, volume=0.5, profit=-10.0, swap=-1.0, commission=-1.5, fee=0.0),
                NS(time=t(15), type=2, volume=0, profit=5000.0, swap=0, commission=0, fee=0), NS(time=t(15), type=2, volume=0, profit=-200.0, swap=0, commission=0, fee=0),
                NS(time=t(16, 23), type=3, volume=0, profit=100.0, swap=0, commission=0, fee=0), NS(time=t(16), type=6, volume=0, profit=-7.0, swap=0, commission=-1.0, fee=0),
                NS(time=t(17, 0), type=1, volume=1.0, profit=100.0, swap=0, commission=0, fee=0)]                      # after the days: moves the balance back


class Config(SimpleTestCase):
    def test_only_complete_blocks_are_accounts_and_the_rest_are_problems(self):
        accounts, problems = coverage.configured(ENV)
        self.assertEqual([(a["n"], a["name"], a["login"]) for a in accounts], [(1, "PXM", 5001)])
        self.assertEqual(len(problems), 2)
        self.assertIn("COVERAGE_2_INVESTOR_PASSWORD", problems[0])
        self.assertIn("digits only", problems[1])


class Reading(SimpleTestCase):
    def acct(self):
        return coverage.configured(ENV)[0][0]

    def test_figures_of_the_days_and_the_account(self):
        term = FakeTerminal()
        r = coverage.read(self.acct(), date(2026, 12, 14), date(2026, 12, 16), api=term, path="C:\\MT5\\terminal64.exe")
        self.assertTrue(r["ok"])
        self.assertEqual((r["balance"], r["equity"], r["floating"], r["investor"]), (10000.0, 10250.5, 250.5, True))
        self.assertEqual(r["positions"], {"count": 2, "lots": 3.5, "swap": -4.25, "profit": 250.5})
        self.assertEqual(r["trade"], {"deals": 2, "lots": 1.5, "profit": 30.0, "swap": -3.0, "commission": -4.5, "fee": -0.5})
        self.assertEqual(r["money"], {"deposits": 5000.0, "withdrawals": 200.0, "credit": 100.0, "other": -8.0})
        self.assertEqual(term.calls[0], ("initialize", {"path": "C:\\MT5\\terminal64.exe", "timeout": coverage.INIT_TIMEOUT_MS}))
        self.assertEqual(term.calls[-1], ("shutdown",))
        history = [c for c in term.calls if c[0] == "history"][0]
        self.assertEqual((history[1].day, history[1].hour), (14, 0))                                  # asked from the first midnight on
        # the days moved the balance by 34.5 - 12.5 + 5000 - 200 - 8 = 4814 (the credit and the deal before do not); one deal after them added 100
        self.assertEqual((r["closing_balance"], r["opening_balance"], r["net_result"]), (9900.0, 5086.0, 22.0))
        self.assertEqual(r["server_utc_offset"], None)

    def test_a_refused_login_is_an_error_text_without_the_password(self):
        term = FakeTerminal(login_ok=False)
        term.last_error = lambda: (-6, "bad s3cretPW! given")
        r = coverage.read(self.acct(), date(2026, 12, 14), date(2026, 12, 16), api=term)
        self.assertFalse(r["ok"])
        self.assertIn("Login refused", r["error"])
        self.assertNotIn("s3cretPW", r["error"])
        self.assertEqual(term.calls[-1], ("shutdown",))

    def test_a_missing_package_is_said_plainly(self):
        with mock.patch.dict("sys.modules", {"MetaTrader5": None}):
            r = coverage.read(self.acct(), date(2026, 12, 14), date(2026, 12, 16))
        self.assertFalse(r["ok"])
        self.assertIn("not installed", r["error"])


_real_read = coverage.read


class Command(SimpleTestCase):
    def run_it(self, term):
        out = StringIO()
        with mock.patch.dict("os.environ", ENV, clear=False), mock.patch("mt5.coverage.read", side_effect=lambda a, s, e, api=None, path="": _real_read(a, s, e, api=term, path=path)):
            call_command("check_coverage_accounts", "--from", "2026-12-14", "--to", "2026-12-16", stdout=out)
        return out.getvalue()

    def test_an_investor_login_that_matches_is_ok(self):
        text = self.run_it(FakeTerminal())
        self.assertIn("1 of 1 accounts read and matched", text)
        self.assertIn("read-only login: yes", text)
        self.assertIn("swap so far -4.25", text)
        self.assertIn("PROBLEM: COVERAGE_2", text)
        self.assertNotIn("s3cretPW", text)

    def test_a_master_login_and_a_wrong_account_are_flagged(self):
        text = self.run_it(FakeTerminal(trade_allowed=True, logged_in=9999))
        self.assertIn("MISMATCH: MT5 logged in as 9999", text)
        self.assertIn("WARNING: this login is allowed to trade", text)
        self.assertIn("0 of 1 accounts read and matched", text)

