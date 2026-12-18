"""The LP page / lp_eod command: end of day of the coverage accounts for one server day, from a (fake) MetaTrader5 terminal. Read only."""

import json
import time
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.tests import make_owner
from mt5 import coverage, coverage_eod
from mt5.tests.test_coverage import ENV as BASE_ENV, FakeTerminal

ENV = {k: v for k, v in BASE_ENV.items() if k.startswith("COVERAGE_1") or k == "COVERAGE_TERMINAL_PATH"}
ENV.update({"COVERAGE_4_NAME": "VOG", "COVERAGE_4_SERVER": "VOG-Live", "COVERAGE_4_LOGIN": "7043910", "COVERAGE_4_INVESTOR_PASSWORD": "otherSecret9", "COVERAGE_1_SERVER_UTC_OFFSET": "3"})
DAY = date(2026, 12, 15)


class TwoTerminals(FakeTerminal):
    """Logs in to either account; the second one refuses."""

    def login(self, login, password, server):
        self.calls.append(("login", login))
        self.current = login
        return login == 5001

    def account_info(self):
        info = super().account_info()
        info.equity, info.balance, info.profit = (-50.0, 10000.0, -10050.0) if getattr(self, "negative", False) else (info.equity, info.balance, info.profit)
        return info


@override_settings(COVERAGE_EOD_DIR=None)
class EOD(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.now = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)

    def figures(self, term=None, day=DAY, **kw):
        return coverage_eod.day_figures(day, api=term or TwoTerminals(), environ=ENV, now=self.now, **kw)

    def test_one_row_per_account_and_a_refused_login_is_not_read_never_zeros(self):
        res = self.figures()
        ok, bad = (res["rows"][0], res["rows"][1]) if res["rows"][0]["name"] == "PXM" else (res["rows"][1], res["rows"][0])
        self.assertTrue(ok["ok"])
        self.assertEqual((ok["opening_balance"], ok["closing_balance"], ok["net_result"], ok["closed_trades"], ok["deposits"], ok["withdrawals"]), (5073.5, 9908.0, 34.5, 1, 5000.0, 200.0))
        self.assertFalse(bad["ok"])
        self.assertIn("Login refused", bad["error"])
        self.assertNotIn("balance", bad)
        self.assertEqual(res["totals"]["accounts"], 1)
        self.assertEqual(res["totals"]["not_read"], 1)
        self.assertEqual(res["totals"]["closing_balance"], 9908.0)

    def test_no_password_anywhere_in_the_result_or_the_kept_files(self):
        res = self.figures()
        text = json.dumps(res, default=str) + "".join(p.read_text(encoding="utf-8") for p in Path(self.tmp.name).rglob("*.json"))
        for secret in ("s3cretPW", "otherSecret9"):
            self.assertNotIn(secret, text)

    def test_a_past_day_without_a_saved_reading_says_not_available(self):
        row = [r for r in self.figures()["rows"] if r["ok"]][0]
        self.assertEqual(row["eod"], "none")
        self.assertIsNone(row["equity"])
        self.assertIsNone(row["positions_count"])
        self.assertEqual(row["flags"], [])

    def test_a_saved_reading_before_that_server_midnight_gives_the_end_of_day_and_the_flags(self):
        end = coverage_eod.day_end_utc(DAY, 3)                                     # server UTC+3: the day ends at 21:00 UTC
        late = (end - timedelta(minutes=5)).timestamp()
        too_late = (end + timedelta(minutes=5)).timestamp()
        folder = Path(self.tmp.name) / "snap" / "5001"
        folder.mkdir(parents=True)
        for name, taken, equity, count in (("a", late, -20.0, 2), ("b", too_late, 999.0, 0)):
            (folder / f"{name}.json").write_text(json.dumps({"taken_at": taken, "balance": 1.0, "equity": equity, "floating": -3.0, "credit": 0.0, "currency": "USD",
                                                             "positions": {"count": count, "lots": 1.5}, "server_utc_offset": 3}), encoding="utf-8")
        row = [r for r in self.figures()["rows"] if r["ok"]][0]
        self.assertEqual((row["eod"], row["equity"], row["floating"], row["positions_count"], row["positions_lots"]), ("saved", -20.0, -3.0, 2, 1.5))
        self.assertEqual(row["flags"], ["negative equity", "2 open positions at the end of the day"])

    def test_a_finished_day_is_kept_and_mt5_is_not_asked_again(self):
        old = date(2026, 12, 10)
        first = TwoTerminals()
        before = [r for r in self.figures(first, day=old)["rows"] if r["ok"]][0]
        self.assertTrue(any(c[0] == "login" for c in first.calls))
        second = TwoTerminals()
        again = self.figures(second, day=old)
        self.assertEqual([c for c in second.calls if c[0] == "login"], [("login", 7043910)])      # only the account that was not read is asked again
        self.assertEqual([r for r in again["rows"] if r["ok"]][0], before)
        forced = TwoTerminals()
        self.figures(forced, day=old, refresh=True)
        self.assertTrue(any(c[0] == "login" for c in forced.calls))

    def test_the_window_is_stated_with_the_server_clock(self):
        text = self.figures()["window"]
        self.assertIn("15 Dec 2026, 00:00:00 to 23:59:59", text)
        self.assertIn("UTC+3 (.env)", text)

    def test_snapshots_are_kept_and_not_repeated_within_ten_minutes(self):
        term = TwoTerminals()
        self.assertIn("1 account(s) saved, 1 not read", coverage_eod.take_snapshots(api=term, environ=ENV))
        self.assertEqual(len(list((Path(self.tmp.name) / "snap" / "5001").glob("*.json"))), 1)
        self.assertEqual(coverage_eod.take_snapshots(api=term, environ=ENV), "read a few minutes ago")
        self.assertEqual(len(list((Path(self.tmp.name) / "snap" / "5001").glob("*.json"))), 1)

    def test_the_command_prints_the_same_figures(self):
        out = StringIO()
        with mock.patch.dict("os.environ", ENV, clear=False), mock.patch("mt5.coverage.read", side_effect=lambda a, s, e, api=None, path="": _read(a, s, e)):
            call_command("lp_eod", "--date", "2026-12-15", stdout=out)
        text = out.getvalue()
        self.assertIn("balance at the start 5,073.50, at the end 9,908.00", text)
        self.assertIn("NOT READ: Login refused", text)
        self.assertIn("closed 1 trades, 1.00 lots: profit 40.00, swap -2.00, commission -3.00, fees -0.50  = net 34.50", text)
        self.assertNotIn("s3cretPW", text)

    def test_the_page_shows_the_rows_the_window_and_the_totals_and_never_a_password(self):
        user = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True))
        self.client.force_login(user)
        with mock.patch.dict("os.environ", ENV, clear=False), mock.patch("mt5.coverage.read", side_effect=lambda a, s, e, api=None, path="": _read(a, s, e)):
            page = self.client.get(reverse("lp_eod"), {"day": "2026-12-15"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "End of day (EOD):")
        self.assertContains(page, "9,908.00")
        self.assertContains(page, "NOT READ")
        self.assertContains(page, 'id="lp-totals"')
        self.assertNotContains(page, "s3cretPW")
        self.assertNotContains(page, "otherSecret9")

    def test_when_the_web_service_cannot_start_mt5_the_saved_reading_is_shown_and_marked(self):
        self.figures()                                                      # the collector read it, with the terminal available
        broken = FakeTerminal()
        broken.initialize = lambda **kw: False                              # the web service: the terminal does not start
        res = self.figures(broken, refresh=True)
        row = [r for r in res["rows"] if r["name"] == "PXM"][0]
        self.assertTrue(row["ok"] and row["stale"])
        self.assertEqual(row["closing_balance"], 9908.0)
        self.assertIn("did not start", row["stale_error"])
        self.assertEqual(res["totals"]["closing_balance"], 9908.0)
        never_read = [r for r in res["rows"] if r["name"] == "VOG"][0]
        self.assertFalse(never_read["ok"])                                  # nothing was ever saved for this one: NOT READ, not zeros

    def test_collect_keeps_today_and_yesterday_and_a_reading(self):
        text = coverage_eod.collect(api=TwoTerminals(), environ=ENV, now=self.now)
        self.assertIn("1 read, 1 not read", text)
        self.assertIn("readings: 1 account(s) saved, 1 not read", text)
        self.assertEqual(len(list((Path(self.tmp.name) / "rows").glob("*/5001.json"))), 2)

    def test_the_page_is_for_the_money_roles_only(self):
        sales = get_user_model().objects.create_user("agent", password="a" * 12, is_staff=True)
        self.client.force_login(sales)
        self.assertNotEqual(self.client.get(reverse("lp_eod")).status_code, 200)


_real_read = coverage.read


def _read(a, s, e):
    return _real_read(a, s, e, api=TwoTerminals(), path="")
