"""The LP coverage accounts of .env are read through a (here fake) MetaTrader5 terminal, read only, and a password never shows."""

import calendar
from datetime import date, datetime, time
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


class GluedSetting(SimpleTestCase):
    """Add-Content puts a new line on the end of a last line that has no line break: the new setting then sticks to the terminal path."""

    def test_a_setting_stuck_to_the_terminal_path_is_cut_off_and_used_and_reported(self):
        env = {**ENV, "COVERAGE_TERMINAL_PATH": "C:\\MT5\\terminal64.exeCOVERAGE_1_OPENING=2026-09-01:20713"}
        self.assertEqual(coverage.terminal_path(env), "C:\\MT5\\terminal64.exe")
        accounts, problems = coverage.configured(env)
        self.assertEqual(accounts[0]["opening"], (date(2026, 9, 1), 20713.0))
        self.assertTrue(any("COVERAGE_1_OPENING sits on the same line" in p for p in problems))

    def test_a_clean_file_is_left_alone(self):
        self.assertEqual(coverage.terminal_path(ENV), "C:\\MT5\\terminal64.exe")
        self.assertEqual(len(coverage.configured(ENV)[1]), 2)                 # only the two problems of the block tests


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
        self.assertEqual((history[1].day, history[1].hour), (13, 0))                                  # asked from a day early, then cut at the first midnight
        # the days moved the balance by 34.5 - 12.5 + 5000 - 200 - 8 = 4814 (the credit and the deal before do not); one deal after them added 100
        self.assertEqual((r["closing_balance"], r["opening_balance"], r["net_result"]), (9900.0, 5086.0, 22.0))
        self.assertEqual(r["server_utc_offset"], None)

    def test_an_opening_set_in_env_takes_the_money_before_it_out_of_the_opening_and_the_closing(self):
        acct = coverage.configured({**ENV, "COVERAGE_1_OPENING": "2026-12-14:5000"})[0][0]
        self.assertEqual(acct["opening"], (date(2026, 12, 14), 5000.0))
        r = coverage.read(acct, date(2026, 12, 14), date(2026, 12, 16), api=FakeTerminal())
        # the deals give 5,086.00 at the start of the 14th; 5,000.00 counts, so 86.00 is not ours and comes off the balance at the end too
        self.assertEqual((r["excluded"], r["opening_balance"], r["closing_balance"], r["net_result"]), (86.0, 5000.0, 9814.0, 22.0))
        self.assertEqual(r["opening_set"], {"day": "2026-12-14", "amount": 5000.0, "applied": True})
        later = coverage.read(acct, date(2026, 12, 15), date(2026, 12, 16), api=FakeTerminal())       # a later start: the same 86.00 stays out
        self.assertEqual(later["excluded"], 86.0)
        self.assertEqual(later["closing_balance"], 9814.0)

    def test_days_that_start_before_the_set_opening_start_at_it(self):
        acct = coverage.configured({**ENV, "COVERAGE_1_OPENING": "2026-12-15:5000"})[0][0]
        r = coverage.read(acct, date(2026, 12, 14), date(2026, 12, 16), api=FakeTerminal())
        self.assertEqual((r["excluded"], r["opening_balance"], r["closing_balance"]), (73.5, 5000.0, 9826.5))       # 5,000.00 counts from the 15th; what was there before it is not ours
        self.assertTrue(r["opening_set"]["applied"])

    def test_days_that_end_before_the_set_opening_are_not_adjusted_and_say_so(self):
        acct = coverage.configured({**ENV, "COVERAGE_1_OPENING": "2026-12-15:5000"})[0][0]
        r = coverage.read(acct, date(2026, 12, 13), date(2026, 12, 14), api=FakeTerminal())
        self.assertEqual(r["excluded"], 0.0)
        self.assertFalse(r["opening_set"]["applied"])

    def test_an_opening_with_a_time_is_the_balance_right_after_that_minute(self):
        acct = coverage.configured({**ENV, "COVERAGE_1_OPENING": "2026-12-14 12:30:5000"})[0][0]
        self.assertEqual((acct["opening"], acct["opening_time"]), ((date(2026, 12, 14), 5000.0), time(12, 30)))
        self.assertEqual(coverage.opening_moment(acct)[1], "2026-12-14 12:30")
        self.assertEqual(coverage.opening_moment(acct)[0], calendar.timegm(datetime(2026, 12, 14, 12, 31).timetuple()))
        for text in ("2026-12-14 25:61:5000", "2026-12-14 12:30", "x:5000"):
            self.assertIsNone(coverage.configured({**ENV, "COVERAGE_1_OPENING": text})[0][0]["opening"], text)

    def test_a_badly_written_opening_is_a_problem_and_not_used(self):
        accounts, problems = coverage.configured({**ENV, "COVERAGE_1_OPENING": "20713"})
        self.assertIsNone(accounts[0]["opening"])
        self.assertTrue(any("COVERAGE_1_OPENING must look like" in p for p in problems))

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


class HistoryTerminal(FakeTerminal):
    """An account that was funded on 20 Aug, traded before 1 Sep (one trade stays open over the start), and traded after it."""

    def __init__(self, whole=True, **kw):
        super().__init__(**kw)
        self.whole = whole

    def account_info(self):
        info = super().account_info()
        info.balance = 1237.0                                            # 1000 - 103 + 291 + 49
        return info

    def history_deals_get(self, a, b):
        self.calls.append(("history", a, b))
        t = lambda mon, day, hh=12: calendar.timegm(datetime(2026, mon, day, hh).timetuple())          # noqa: E731
        deals = [NS(time=t(8, 20), type=2, entry=0, position_id=0, volume=0, profit=1000.0, swap=0, commission=0, fee=0),                                  # funded
                 NS(time=t(8, 25), type=0, entry=0, position_id=1, volume=2.0, profit=0.0, swap=0, commission=0, fee=0),                                   # trade 1 opens (old)
                 NS(time=t(8, 28), type=0, entry=0, position_id=2, volume=1.0, profit=0.0, swap=0, commission=0, fee=0),                                   # trade 2 opens
                 NS(time=t(8, 29), type=1, entry=1, position_id=2, volume=1.0, profit=-100.0, swap=-1.0, commission=-2.0, fee=0),                           # trade 2 closes before the start
                 NS(time=t(9, 2), type=1, entry=1, position_id=1, volume=2.0, profit=300.0, swap=-5.0, commission=-4.0, fee=0),                            # the old trade closes after the start
                 NS(time=t(9, 3), type=0, entry=0, position_id=3, volume=1.0, profit=0.0, swap=0, commission=0, fee=0),
                 NS(time=t(9, 3, 15), type=1, entry=1, position_id=3, volume=1.0, profit=50.0, swap=0, commission=-1.0, fee=0)]                              # a new trade
        return deals if self.whole else deals[1:]


class History(SimpleTestCase):
    def acct(self):
        return coverage.configured(ENV)[0][0]

    def test_the_balance_before_the_start_the_first_days_and_the_old_trades(self):
        r = coverage.history_check(self.acct(), date(2026, 9, 1), days=3, api=HistoryTerminal())
        self.assertTrue(r["ok"] and r["complete"])
        self.assertEqual((r["deals"], r["trades"], r["first_deal"]), (7, 6, "2026-08-20 12:00"))
        self.assertEqual(r["first_money"], {"time": "2026-08-20 12:00", "amount": 1000.0})
        self.assertEqual(r["walk"], 1237.0)
        self.assertEqual(r["balance_before"], 897.0)                          # 1000 - 100 - 1 - 2 at the end of 31 Aug: what the 1 Sep day starts with
        self.assertEqual(r["before"], {"trades": 1, "volume": 1.0, "profit": -100.0, "swap": -1.0, "commission": -2.0})
        self.assertEqual(r["carried"], {"trades": 1, "volume": 2.0, "profit": 300.0, "swap": -5.0, "commission": -4.0})
        self.assertEqual([(e["day"], e["balance"]) for e in r["day_ends"]], [("2026-09-01", 897.0), ("2026-09-02", 1188.0), ("2026-09-03", 1237.0)])

    def test_a_history_that_does_not_add_up_to_the_balance_is_called_incomplete(self):
        r = coverage.history_check(self.acct(), date(2026, 9, 1), api=HistoryTerminal(whole=False))
        self.assertTrue(r["ok"])
        self.assertFalse(r["complete"])
        self.assertNotEqual(r["gap"], 0.0)

    def test_a_refused_login_is_not_read_and_no_password_shows(self):
        term = FakeTerminal(login_ok=False)
        term.last_error = lambda: (-6, "bad s3cretPW! given")
        r = coverage.history_check(self.acct(), date(2026, 9, 1), api=term)
        self.assertFalse(r["ok"])
        self.assertNotIn("s3cretPW", r["error"])
        self.assertEqual(term.calls[-1], ("shutdown",))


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



class HistoryCommand(SimpleTestCase):
    def run_it(self, term):
        out = StringIO()
        real = coverage.history_check
        with mock.patch.dict("os.environ", ENV, clear=False), mock.patch("mt5.coverage.history_check", side_effect=lambda a, s, days=3, api=None, path="": real(a, s, days=days, api=term, path=path)):
            call_command("check_coverage_history", "--from", "2026-09-01", stdout=out)
        return out.getvalue()

    def test_it_prints_the_start_balance_the_completeness_and_the_old_trades_without_a_password(self):
        text = self.run_it(HistoryTerminal())
        self.assertIn("history complete: yes", text)
        self.assertIn("balance at the start of 2026-09-01 (= end of the day before): 897.00 USD", text)
        self.assertIn("balance at the end of 2026-09-02: 1,188.00", text)
        self.assertIn("trades closed before 2026-09-01: 1 (1.00 lots), profit -100.00", text)
        self.assertIn("(old trades): 1 (2.00 lots), profit 300.00, swap -5.00, commission -4.00", text)
        self.assertNotIn("s3cretPW", text)

    def test_it_says_when_deals_carry_a_fraction_of_a_cent(self):
        class SubCent(HistoryTerminal):
            def history_deals_get(self, a, b):
                deals = super().history_deals_get(a, b)
                deals[3].profit = -100.004                              # one trade with a fraction of a cent
                return deals

        text = self.run_it(SubCent())
        self.assertIn("1 deals carry a fraction of a cent", text)
        self.assertIn("MT5 books every deal in cents", text)

    def test_it_says_when_the_history_is_not_whole(self):
        text = self.run_it(HistoryTerminal(whole=False))
        self.assertIn("history complete: NO", text)
        self.assertIn("can be wrong for this account", text)


class MoneyEntries(SimpleTestCase):
    def run_it(self, term):
        out = StringIO()
        real = coverage.money_entries
        with mock.patch.dict("os.environ", ENV, clear=False), mock.patch("mt5.coverage.money_entries", side_effect=lambda a, api=None, path="": real(a, api=term, path=path)):
            call_command("lp_money_entries", "--from", "2026-08-01", stdout=out)
        return out.getvalue()

    def test_every_non_trade_entry_is_listed_with_the_balance_after_it_and_no_password(self):
        text = self.run_it(HistoryTerminal())
        self.assertIn("1 non-trade entry from 2026-08-01", text)
        self.assertIn("2026-08-20 12:00  balance", text)
        self.assertIn("1,000.00   balance after       1,000.00", text)
        self.assertIn("2026-08 0.00", text)                      # the month started with nothing
        self.assertIn("2026-09 897.00", text)                    # and September with what the trades of August left
        self.assertNotIn("s3cretPW", text)

    def test_a_history_that_does_not_add_up_says_so(self):
        text = self.run_it(HistoryTerminal(whole=False))
        self.assertIn("MT5 did not give the whole history", text)
        self.assertIn("0 non-trade entries", text)

    def test_a_refused_login_is_not_read(self):
        text = self.run_it(FakeTerminal(login_ok=False))
        self.assertIn("NOT READ", text)
