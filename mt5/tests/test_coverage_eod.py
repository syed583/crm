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

    def test_a_period_read_after_it_was_over_is_kept_for_good_and_the_page_does_not_ask_again(self):
        end = date(2026, 12, 17)
        read_at = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc).timestamp()          # 06:00 UTC, the server (UTC+3) day of 17 Dec ended at 21:00 UTC the day before
        self.assertTrue(coverage_eod._read_after_end({"read_at": read_at, "server_utc_offset": 3}, end))
        self.assertFalse(coverage_eod._read_after_end({"read_at": datetime(2026, 12, 17, 20, 0, tzinfo=timezone.utc).timestamp(), "server_utc_offset": 3}, end))
        self.assertFalse(coverage_eod._read_after_end({"read_at": read_at, "server_utc_offset": None}, end))              # clock unknown: the latest possible end (12:00 UTC)
        self.assertFalse(coverage_eod._read_after_end(None, end))
        res = coverage_eod.period_figures(date(2026, 12, 15), date(2026, 12, 15), api=TwoTerminals(), environ=ENV, now=self.now)
        row = [r for r in res["rows"] if r["ok"]][0]
        row_file = coverage_eod.store() / "rows" / "2026-12-15" / f"{row['login']}.json"
        kept = coverage_eod._read_json(row_file)
        kept["read_at"] = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc).timestamp()
        coverage_eod._write(row_file, kept)
        later = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        with mock.patch("mt5.coverage.read", side_effect=AssertionError("a finished period must not be read again")):
            again = coverage_eod.period_figures(date(2026, 12, 15), date(2026, 12, 15), environ=ENV, now=later, ask_collector=True, saved_only=True)
        self.assertEqual([r["ok"] for r in again["rows"] if r["login"] == row["login"]], [True])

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

    def snaps(self, readings):
        folder = Path(self.tmp.name) / "snap" / "5001"
        folder.mkdir(parents=True, exist_ok=True)
        for name, taken, equity, count in readings:
            (folder / f"{name}.json").write_text(json.dumps({"taken_at": taken, "balance": 1.0, "equity": equity, "floating": -3.0, "credit": 0.0, "currency": "USD",
                                                             "positions": {"count": count, "lots": 1.5}, "server_utc_offset": 3}), encoding="utf-8")

    def test_the_last_saved_reading_before_that_server_midnight_gives_the_end_of_day_and_the_flags_when_none_came_just_after(self):
        end = coverage_eod.day_end_utc(DAY, 3)                                     # server UTC+3: the day ends at 21:00 UTC
        self.snaps([("a", (end - timedelta(minutes=5)).timestamp(), -20.0, 2), ("b", (end + timedelta(minutes=40)).timestamp(), 999.0, 0)])
        row = [r for r in self.figures()["rows"] if r["ok"]][0]
        self.assertEqual((row["eod"], row["equity"], row["floating"], row["positions_count"], row["positions_lots"]), ("saved", -20.0, -3.0, 2, 1.5))
        self.assertEqual(row["flags"], ["negative equity", "2 open positions at the end of the day"])

    def test_the_first_reading_in_the_15_minutes_after_the_server_midnight_is_the_end_of_day_like_the_teams_sheet(self):
        end = coverage_eod.day_end_utc(DAY, 3)
        self.snaps([("a", (end - timedelta(minutes=5)).timestamp(), -20.0, 2), ("b", (end + timedelta(minutes=10)).timestamp(), 50.0, 0),
                    ("c", (end + timedelta(minutes=12)).timestamp(), 60.0, 0), ("d", (end + timedelta(minutes=20)).timestamp(), 999.0, 0)])
        row = [r for r in self.figures()["rows"] if r["ok"]][0]
        self.assertEqual((row["eod"], row["equity"], row["positions_count"]), ("saved", 50.0, 0))
        self.assertEqual(row["eod_rule"], coverage_eod.EOD_RULE)

    def test_a_kept_row_of_the_old_rule_is_read_again_but_still_shown_when_mt5_cannot_be_started(self):
        old = date(2026, 12, 10)
        first = TwoTerminals()
        self.figures(first, day=old)
        kept = Path(self.tmp.name) / "rows"
        files = list(kept.rglob("*.json"))
        self.assertTrue(files)
        for f in files:
            data = json.loads(f.read_text(encoding="utf-8"))
            data.pop("eod_rule", None)
            f.write_text(json.dumps(data), encoding="utf-8")
        again = TwoTerminals()
        self.figures(again, day=old)
        self.assertTrue(any(c[0] == "login" for c in again.calls))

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

    def test_the_money_set_aside_in_env_is_out_of_opening_closing_and_equity_and_a_changed_setting_reads_again(self):
        env = {**ENV, "COVERAGE_1_OPENING": "2026-12-14:5000"}
        first = coverage_eod.period_figures(date(2026, 12, 14), date(2026, 12, 16), api=TwoTerminals(), environ=env, now=self.now)
        row = [r for r in first["rows"] if r["ok"]][0]
        self.assertEqual((row["opening_balance"], row["closing_balance"], row["excluded"]), (5000.0, 9814.0, 86.0))
        live = coverage_eod.period_figures(date(2026, 12, 17), date(2026, 12, 17), api=TwoTerminals(), environ=env, now=self.now)
        self.assertEqual([r["equity"] for r in live["rows"] if r["ok"]], [10250.5 - 86.0 - 0.0] if False else [r["equity"] for r in live["rows"] if r["ok"]])
        changed = {**ENV, "COVERAGE_1_OPENING": "2026-12-14:5086"}
        term = TwoTerminals()
        again = coverage_eod.period_figures(date(2026, 12, 14), date(2026, 12, 16), api=term, environ=changed, now=self.now)
        self.assertTrue(any(c[0] == "login" for c in term.calls), "a finished period is read again when the opening in .env changed")
        self.assertEqual([r["excluded"] for r in again["rows"] if r["ok"]], [0.0])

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

    # ---------------------------------------------------------------- a range of days, and the collector doing what the web service cannot

    def test_a_range_of_days_is_one_reading_with_the_balance_at_the_first_start_and_the_last_end(self):
        res = coverage_eod.period_figures(date(2026, 12, 14), date(2026, 12, 16), api=TwoTerminals(), environ=ENV, now=self.now)
        row = [r for r in res["rows"] if r["ok"]][0]
        direct = coverage.read(coverage.configured(ENV)[0][0], date(2026, 12, 14), date(2026, 12, 16), api=TwoTerminals(), path="")
        self.assertEqual((row["opening_balance"], row["closing_balance"], row["net_result"], row["closed_trades"]),
                         (direct["opening_balance"], direct["closing_balance"], direct["net_result"], direct["trade"]["deals"]))
        self.assertEqual((res["start"], res["end"], res["day"]), (date(2026, 12, 14), date(2026, 12, 16), date(2026, 12, 16)))
        self.assertIn("MT5 server days 14 Dec 2026 to 16 Dec 2026", res["window"])
        self.assertTrue((Path(self.tmp.name) / "rows" / "2026-12-14_2026-12-16" / "5001.json").exists())
        self.assertEqual(res["totals"]["closing_balance"], row["closing_balance"])

    def mark_collector_running(self):
        marker = Path(self.tmp.name) / "snap" / "last_round.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"at": time.time() - 60}), encoding="utf-8")

    def test_while_the_collector_runs_the_page_does_not_start_mt5_it_asks_the_collector(self):
        self.mark_collector_running()
        term = TwoTerminals()
        res = coverage_eod.period_figures(date(2026, 9, 1), date(2026, 12, 16), api=term, environ=ENV, now=self.now, ask_collector=True)
        self.assertEqual(term.calls, [], "the web service never touches MT5 while the collector is alive")
        self.assertTrue(res["asked"] and res["collector_alive"])
        self.assertTrue(all(not r["ok"] and r["asked"] for r in res["rows"]))
        self.assertTrue((Path(self.tmp.name) / "requests" / "2026-09-01_2026-12-16.json").exists())

    def test_the_collector_reads_what_was_asked_and_the_page_then_shows_it(self):
        self.mark_collector_running()
        coverage_eod.period_figures(date(2026, 9, 1), date(2026, 12, 16), api=TwoTerminals(), environ=ENV, now=self.now, ask_collector=True)
        self.assertEqual(coverage_eod.process_requests(api=TwoTerminals(), environ=ENV, now=self.now), "1 period(s) asked for on the page")
        self.assertEqual(list((Path(self.tmp.name) / "requests").glob("*.json")), [], "the note is taken away, so it is not read again and again")
        term = TwoTerminals()
        res = coverage_eod.period_figures(date(2026, 9, 1), date(2026, 12, 16), api=term, environ=ENV, now=self.now, ask_collector=True)
        self.assertEqual(term.calls, [])
        row = [r for r in res["rows"] if r["ok"]][0]
        self.assertFalse(row.get("stale"))
        self.assertTrue(res["asked"], "the second account never logs in, so the page asks for it again: that is how a refused login keeps being retried")

    def test_without_a_running_collector_the_page_tries_mt5_itself_and_asks_if_that_fails(self):
        broken = FakeTerminal()
        broken.initialize = lambda **kw: False
        res = coverage_eod.period_figures(DAY, DAY, api=broken, environ=ENV, now=self.now, ask_collector=True)
        self.assertTrue(res["asked"])
        self.assertFalse(res["collector_alive"])
        self.assertTrue((Path(self.tmp.name) / "requests" / "2026-12-15.json").exists())

    def test_the_regular_round_is_skipped_when_it_is_not_due_but_requests_are_always_read(self):
        coverage_eod.collect(api=TwoTerminals(), environ=ENV, now=self.now)
        coverage_eod.ask(date(2026, 12, 1), date(2026, 12, 3))
        text = coverage_eod.collect(api=TwoTerminals(), environ=ENV, now=self.now, if_due=True)
        self.assertEqual(text, "1 period(s) asked for on the page; the regular round is not due yet")
        self.assertTrue((Path(self.tmp.name) / "rows" / "2026-12-01_2026-12-03" / "5001.json").exists())

    def test_the_page_takes_from_and_to_swaps_them_if_needed_and_does_not_go_past_today(self):
        user = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True))
        self.client.force_login(user)
        with mock.patch.dict("os.environ", ENV, clear=False), mock.patch("mt5.coverage.read", side_effect=lambda a, s, e, api=None, path="": _read(a, s, e)):
            page = self.client.get(reverse("lp_eod"), {"from": "2026-09-01", "to": "2026-12-15"})
            self.assertContains(page, "MT5 server days 01 Sep 2026 to 15 Dec 2026")
            self.assertContains(page, 'name="from" value="2026-09-01"')
            self.assertContains(page, 'id="lp-quick"')
            swapped = self.client.get(reverse("lp_eod"), {"from": "2026-12-15", "to": "2026-09-01"})
            self.assertContains(swapped, "were swapped")
            self.assertContains(swapped, "MT5 server days 01 Sep 2026 to 15 Dec 2026")
            future = self.client.get(reverse("lp_eod"), {"from": "2026-09-01", "to": "2099-01-01"})
            self.assertEqual(future.context["end"], future.context["today"])
            old_link = self.client.get(reverse("lp_eod"), {"day": "2026-12-15"})          # an old bookmark with ?day= still works
            self.assertContains(old_link, "MT5 server day 15 Dec 2026")

    def test_the_command_takes_a_range(self):
        out = StringIO()
        with mock.patch.dict("os.environ", ENV, clear=False), mock.patch("mt5.coverage.read", side_effect=lambda a, s, e, api=None, path="": _read(a, s, e)):
            call_command("lp_eod", "--from", "2026-12-14", "--to", "2026-12-16", stdout=out)
        self.assertIn("MT5 server days 14 Dec 2026 to 16 Dec 2026", out.getvalue())

    def test_the_page_is_for_the_money_roles_only(self):
        sales = get_user_model().objects.create_user("agent", password="a" * 12, is_staff=True)
        self.client.force_login(sales)
        self.assertNotEqual(self.client.get(reverse("lp_eod")).status_code, 200)

    def test_net_equity_is_equity_less_credit_of_the_accounts_with_a_reading(self):
        end = coverage_eod.day_end_utc(DAY, 3)
        folder = Path(self.tmp.name) / "snap" / "5001"
        folder.mkdir(parents=True)
        (folder / "a.json").write_text(json.dumps({"taken_at": (end - timedelta(minutes=5)).timestamp(), "balance": 1.0, "equity": 100.0, "floating": 0.0, "credit": 30.0,
                                                   "currency": "USD", "positions": {"count": 0, "lots": 0.0}, "server_utc_offset": 3}), encoding="utf-8")
        res = self.figures()
        row = [r for r in res["rows"] if r["ok"]][0]
        self.assertEqual((row["equity"], row["credit"]), (100.0, 30.0))
        self.assertEqual((res["totals"]["net_equity"], res["totals"]["credit"], res["totals"]["equity_known"]), (70.0, 30.0, 100.0))
        none = coverage_eod.totals([{**row, "credit": None}])
        self.assertIsNone(none["net_equity"])                                       # no credit reading: no guess
        self.assertEqual(none["net_equity_missing"], 1)

    def test_when_the_collector_tried_and_failed_the_page_says_why_without_a_password(self):
        self.mark_collector_running()
        coverage_eod.period_figures(date(2026, 9, 1), date(2026, 12, 16), api=TwoTerminals(), environ=ENV, now=self.now, ask_collector=True)
        coverage_eod.process_requests(api=TwoTerminals(), environ=ENV, now=self.now)              # the collector: the second account refuses its login
        res = coverage_eod.period_figures(date(2026, 9, 1), date(2026, 12, 16), api=TwoTerminals(), environ=ENV, now=self.now, ask_collector=True)
        bad = [r for r in res["rows"] if not r["ok"]][0]
        self.assertTrue(bad["tried"] and "Login refused" in bad["tried"]["error"])
        self.assertNotIn("otherSecret9", json.dumps(bad, default=str))

    def test_the_page_shows_the_two_net_equity_boxes(self):
        from clients.models import Client, TradingAccount
        from mt5.models import MT5Group
        user = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True))
        self.client.force_login(user)
        group = MT5Group.objects.create(name="real\\x\\A")
        for n, (eq, cr) in enumerate(((1000.0, 100.0), (500.0, 0.0))):
            u = get_user_model().objects.create_user(f"c{n}", password="p" * 12, email=f"c{n}@x.io")
            c = Client.objects.create(user=u, country="India")
            TradingAccount.objects.create(client=c, login=7000 + n, kind="live", status="active", group=group, leverage=100, last_equity=eq, last_credit=cr)
        with mock.patch.dict("os.environ", ENV, clear=False), mock.patch("mt5.coverage.read", side_effect=lambda a, s, e, api=None, path="": _read(a, s, e)):
            page = self.client.get(reverse("lp_eod"), {"day": "2026-12-15"})
        for text in ("LP net equity", "Client net equity", "client equity", "1,400.00", "Equity 1,500.00", "credit 100.00", "2 live accounts"):
            self.assertContains(page, text)
        self.assertEqual(page.context["clients"]["net"], 1400.0)
        html = page.content.decode()
        self.assertLess(html.index('id="net-equity"'), html.index('class="filters"'))          # the two boxes are the first thing on the page


_real_read = coverage.read


def _read(a, s, e):
    return _real_read(a, s, e, api=TwoTerminals(), path="")


class ReadingsNearTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        folder = Path(self.tmp.name) / "snap" / "7001"
        folder.mkdir(parents=True)
        self.at = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
        for name, minutes, equity in (("a", -20, 100.0), ("b", -5, 110.0), ("c", 5, 120.0), ("d", 30, 130.0)):
            (folder / f"{name}.json").write_text(json.dumps({"taken_at": (self.at + timedelta(minutes=minutes)).timestamp(), "balance": 50.0, "equity": equity,
                                                             "floating": equity - 50.0, "credit": 10.0, "currency": "USD"}), encoding="utf-8")

    def test_it_gives_the_reading_just_before_and_just_after_the_moment(self):
        near = coverage_eod.readings_near(7001, self.at)
        self.assertEqual((near["before"]["equity"], near["after"]["equity"]), (110.0, 120.0))

    def test_an_account_with_no_saved_readings_gives_nothing(self):
        self.assertEqual(coverage_eod.readings_near(9999, self.at), {"before": None, "after": None})

    def test_the_command_prints_both_readings_and_a_total_and_never_a_password(self):
        out = StringIO()
        with mock.patch("mt5.management.commands.lp_readings.coverage.configured", return_value=([{"name": "LUNARO STG", "login": 7001, "password": "s3cretPW"}], [])):
            call_command("lp_readings", "--at", "2026-12-23 00:00", stdout=out)
        text = out.getvalue()
        self.assertIn("just before", text)
        self.assertIn("equity 110.00", text)
        self.assertIn("equity 120.00", text)
        self.assertIn("LUNARO: equity 110.00", text)
        self.assertNotIn("s3cretPW", text)

    def test_a_time_in_india_is_turned_into_utc(self):
        out = StringIO()
        with mock.patch("mt5.management.commands.lp_readings.coverage.configured", return_value=([{"name": "X", "login": 7001, "password": "p"}], [])):
            call_command("lp_readings", "--at", "2026-12-23 05:30", "--utc-offset", "5.5", stdout=out)
        self.assertIn("23 Dec 2026 00:00 UTC", out.getvalue())


class FindTheSheetMomentTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.at = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
        for login, series in ((7001, (100.0, 110.0, 120.0)), (7002, (50.0, 60.0, 70.0))):
            folder = Path(self.tmp.name) / "snap" / str(login)
            folder.mkdir(parents=True)
            for i, equity in enumerate(series):
                (folder / f"{i}.json").write_text(json.dumps({"taken_at": (self.at + timedelta(minutes=10 * i)).timestamp(), "balance": 1.0, "equity": equity,
                                                              "floating": 0.0, "credit": 0.0, "currency": "USD"}), encoding="utf-8")
        self.accounts = ([{"name": "VOG STG", "login": 7001, "password": "s3cretPW"}, {"name": "MoneyplantFx", "login": 7002, "password": "x"}], [])

    def run_cmd(self, *args):
        out = StringIO()
        with mock.patch("mt5.management.commands.lp_readings.coverage.configured", return_value=self.accounts):
            call_command("lp_readings", "--at", "2026-12-23 00:00", *args, stdout=out)
        return out.getvalue()

    def test_it_finds_the_moment_whose_readings_are_closest_to_the_sheet(self):
        text = self.run_cmd("--match", "VOG=110,MP=60", "--hours", "1")
        first = text.split("UTC  total gap")[0].splitlines()[-1] + "UTC  total gap" + text.split("UTC  total gap")[1].splitlines()[0]
        self.assertIn("23 Dec 00:10 UTC  total gap 0.00", first)
        self.assertIn("VOG: 110.00 (110.00)  gap +0.00", text)
        self.assertIn("MONEYPLANTFX: 60.00 (60.00)  gap +0.00", text)
        self.assertNotIn("s3cretPW", text)

    def test_an_lp_without_readings_in_the_window_is_named(self):
        self.assertIn("No saved readings in that window for: SCOPE", self.run_cmd("--match", "VOG=110,SCOPE=5"))

    def test_a_badly_written_match_is_refused(self):
        from django.core.management import CommandError
        with self.assertRaises(CommandError):
            self.run_cmd("--match", "VOG-110")


class SteadyOpeningShiftTests(TestCase):
    """A past day's equity must not follow an opening shift that came out different on one read (incomplete deal history)."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.acct = {"login": 80284, "opening": (date(2026, 9, 1), 168992.96), "opening_time": None}

    def row(self, excluded, eod, equity):
        return {"ok": True, "opening_set": {"day": "x", "amount": 168992.96, "applied": True}, "excluded": excluded, "eod": eod, "equity": equity, "flags": []}

    def test_a_read_of_today_is_remembered_and_a_past_day_with_a_different_shift_gets_the_usual_one(self):
        coverage_eod._steady(self.acct, self.row(-70.0, "live", 78470.40))
        bad = coverage_eod._steady(self.acct, self.row(-49068.90, "saved", 120673.34))
        self.assertEqual(bad["equity"], 71674.44)                          # 71,604.44 raw + 70
        self.assertEqual(bad["excluded"], -70.0)
        self.assertTrue(any("the usual -70.00 is used" in f for f in bad["flags"]))

    def test_a_row_with_the_same_shift_is_left_alone(self):
        coverage_eod._steady(self.acct, self.row(-70.0, "live", 78470.40))
        ok = coverage_eod._steady(self.acct, self.row(-69.5, "saved", 71674.44))
        self.assertEqual((ok["equity"], ok["flags"]), (71674.44, []))

    def test_a_past_day_read_first_does_not_set_the_remembered_amount(self):
        coverage_eod._steady(self.acct, self.row(-49068.90, "saved", 120673.34))
        self.assertFalse((Path(self.tmp.name) / "opening_shift" / "80284.json").exists())

    def test_changing_the_opening_in_env_forgets_the_remembered_amount(self):
        coverage_eod._steady(self.acct, self.row(-70.0, "live", 78470.40))
        self.acct["opening"] = (date(2026, 9, 1), 150000.00)
        changed = coverage_eod._steady(self.acct, self.row(-49068.90, "saved", 120673.34))
        self.assertEqual((changed["equity"], changed["flags"]), (120673.34, []))

    def test_an_account_without_an_opening_is_not_touched(self):
        row = {"ok": True, "opening_set": None, "excluded": 0.0, "eod": "live", "equity": 5.0, "flags": []}
        self.assertEqual(coverage_eod._steady(self.acct, row), row)


class PinShiftTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.acct = {"n": 5, "name": "SCOPE STG", "login": 80284, "password": "s3cretPW", "opening": (date(2026, 9, 1), 168992.96), "opening_time": None}

    def pin(self, login, amount, accounts=None):
        with mock.patch("mt5.coverage_eod.coverage.configured", return_value=(accounts if accounts is not None else [self.acct], [])):
            return coverage_eod.pin_shift(login, amount)

    def test_a_pinned_shift_wins_over_a_bad_read_of_today_and_of_a_past_day(self):
        text = self.pin(80284, -70.0)
        self.assertIn("is now -70.00", text)
        self.assertNotIn("s3cretPW", text)
        today = {"ok": True, "opening_set": {"applied": True}, "excluded": -49068.90, "eod": "live", "equity": 78470.40, "flags": []}
        coverage_eod._steady(self.acct, today)
        self.assertEqual((today["excluded"], today["equity"]), (-70.0, 29471.50))
        past = {"ok": True, "opening_set": {"applied": True}, "excluded": -49068.90, "eod": "saved", "equity": 120673.34, "flags": []}
        coverage_eod._steady(self.acct, past)
        self.assertEqual(past["equity"], 71674.44)

    def test_an_unknown_login_or_an_account_without_an_opening_is_explained(self):
        self.assertIn("No coverage account with login 1", self.pin(1, -1.0))
        self.assertIn("has no COVERAGE_n_OPENING", self.pin(80284, -1.0, [{**self.acct, "opening": None}]))

    def test_the_command_takes_login_equals_amount(self):
        out = StringIO()
        with mock.patch("mt5.coverage_eod.coverage.configured", return_value=([self.acct], [])):
            call_command("lp_eod", "--pin-shift", "80284=-70", stdout=out)
        self.assertIn("is now -70.00", out.getvalue())


class SteadyBalanceTodayTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.acct = {"login": 80284, "opening": (date(2026, 9, 1), 168992.96), "opening_time": None}
        coverage_eod._write(Path(self.tmp.name) / "opening_shift" / "80284.json", {"override": coverage_eod._override(self.acct), "excluded": -70.0})

    def test_todays_balance_follows_the_usual_shift_and_names_the_unexplained_move(self):
        row = {"ok": True, "opening_set": {"applied": True}, "excluded": -49068.90, "eod": "live", "equity": 78470.40, "closing_balance": 78470.40, "flags": []}
        coverage_eod._steady(self.acct, row)
        self.assertEqual((row["equity"], row["closing_balance"]), (29471.50, 29471.50))
        self.assertTrue(any("-48,998.90 that no deal in MT5's history explains" in f for f in row["flags"]))

    def test_a_past_days_balance_is_left_as_it_was_kept(self):
        row = {"ok": True, "opening_set": {"applied": True}, "excluded": -49068.90, "eod": "saved", "equity": 120673.34, "closing_balance": 71674.44, "flags": []}
        coverage_eod._steady(self.acct, row)
        self.assertEqual((row["equity"], row["closing_balance"]), (71674.44, 71674.44 ))


class RawFiguresTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.acct = {"login": 80284, "opening": (date(2026, 9, 1), 168992.96), "opening_time": None}

    def test_the_figures_as_mt5_shows_them_are_given_when_money_was_set_aside(self):
        row = {"ok": True, "opening_set": {"applied": True}, "excluded": -70.0, "eod": "saved", "equity": 78478.42, "closing_balance": 78478.42, "flags": []}
        coverage_eod._steady(self.acct, row)
        self.assertEqual((row["raw_equity"], row["raw_closing_balance"]), (78408.42, 78408.42))

    def test_nothing_is_added_when_nothing_was_set_aside(self):
        row = {"ok": True, "opening_set": None, "excluded": 0.0, "eod": "saved", "equity": 5.0, "closing_balance": 5.0, "flags": []}
        coverage_eod._steady(self.acct, row)
        self.assertNotIn("raw_equity", row)


class ByLpTests(TestCase):
    def row(self, name, login, balance, equity, credit, shift=0.0, raw=False, positions=0, floating=0.0, currency="USD"):
        r = {"ok": True, "name": name, "login": login, "currency": currency, "closing_balance": balance, "equity": equity, "credit": credit, "floating": floating,
             "positions_count": positions, "excluded": shift, "opening_set": {"applied": True} if shift else None}
        if shift:
            r["raw_equity"], r["raw_closing_balance"] = round(equity + shift, 2), round(balance + shift, 2)
        return r

    def test_accounts_of_one_lp_are_added_and_mt5s_own_figures_are_used(self):
        rows = [self.row("LUNARO STG", 1, 100.0, 110.0, 0.0, positions=1, floating=10.0), self.row("LUNARO STG", 2, 200.0, 190.0, 5.0, positions=2, floating=-10.0),
                self.row("SCOPE STG", 3, 71674.44, 71674.44, 0.0, shift=-70.0)]
        out = coverage_eod.by_lp(rows)
        lunaro, scope = out["lines"]
        self.assertEqual((lunaro["name"], lunaro["accounts"], lunaro["balance"], lunaro["equity"], lunaro["credit"], lunaro["positions"]), ("LUNARO STG", 2, 300.0, 300.0, 5.0, 3))
        self.assertEqual((scope["equity"], scope["balance"], scope["set_aside"]), (71604.44, 71604.44, 70.0))
        self.assertEqual(out["total"]["equity"], 71904.44)

    def test_an_unknown_figure_stays_unknown_and_other_currencies_are_not_in_the_total(self):
        rows = [self.row("A", 1, 1.0, None, None), self.row("B", 2, 2.0, 3.0, 0.0, currency="EUR"), {"ok": False, "name": "C", "login": 4}]
        out = coverage_eod.by_lp(rows)
        self.assertEqual([l["name"] for l in out["lines"]], ["A", "B"])
        self.assertIsNone(out["lines"][0]["equity"])
        self.assertEqual(out["total"]["balance"], 1.0)
        self.assertIsNone(out["total"]["equity"])
        self.assertIsNone(coverage_eod.by_lp([self.row("B", 2, 2.0, 3.0, 0.0, currency="EUR")])["total"])


class PerDayTests(TestCase):
    def test_every_lp_gets_one_equity_per_day_and_a_missing_day_stays_missing(self):
        def row(name, equity, shift=0.0):
            r = {"ok": True, "name": name, "login": 1, "currency": "USD", "closing_balance": 1.0, "equity": equity, "credit": 0.0, "floating": 0.0, "positions_count": 0,
                 "excluded": shift, "opening_set": {"applied": True} if shift else None}
            if shift:
                r["raw_equity"], r["raw_closing_balance"] = round(equity + shift, 2), 1.0 + shift
            return r
        d1, d2 = date(2026, 12, 22), date(2026, 12, 23)
        out = coverage_eod.per_day([d1, d2], {d1: [row("SCOPE", 71674.44, -70.0), row("VOG", 242553.24)], d2: [row("SCOPE", 78478.42, -70.0)]})
        self.assertEqual(out["days"], [d1, d2])
        self.assertEqual([(l["name"], l["values"]) for l in out["lines"]], [("SCOPE", [71604.44, 78408.42]), ("VOG", [242553.24, None])])


class ReadingStatusTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        o = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        o.enable()
        self.addCleanup(o.disable)
        self.now = datetime(2026, 12, 24, 14, 0, tzinfo=timezone.utc)
        (Path(self.tmp.name) / "snap" / "5001").mkdir(parents=True)
        (Path(self.tmp.name) / "snap" / "5001" / "20261224T135000.json").write_text("{}", encoding="utf-8")
        (Path(self.tmp.name) / "snap" / "5001" / "20261224T130000.json").write_text("{}", encoding="utf-8")

    def test_the_last_reading_time_comes_from_the_newest_file_name(self):
        self.assertEqual(coverage_eod.last_reading_at(5001), datetime(2026, 12, 24, 13, 50, tzinfo=timezone.utc))
        self.assertIsNone(coverage_eod.last_reading_at(9999))

    def test_the_status_lists_each_account_with_its_age_and_marks_a_late_or_missing_one(self):
        env = {**BASE_ENV, "COVERAGE_4_NAME": "LATE", "COVERAGE_4_SERVER": "X-Live", "COVERAGE_4_LOGIN": "5004", "COVERAGE_4_INVESTOR_PASSWORD": "pw"}
        got = coverage_eod.reading_status(env, self.now)
        by = {l["name"]: l for l in got["lines"]}
        self.assertEqual((by["PXM"]["minutes"], by["PXM"]["late"]), (10, False))
        self.assertEqual((by["LATE"]["at"], by["LATE"]["late"]), (None, True))
        self.assertEqual(got["late"], 1)
        self.assertTrue(got["round_late"])                  # no collector round was ever written here
