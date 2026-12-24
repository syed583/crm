from datetime import date, datetime, timezone
from io import StringIO
from tempfile import TemporaryDirectory
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from mt5 import abook_days, abook_sheet


def sheet(net=66435.97, lunaro_equity=518909.26, balance=-43089.78):
    lines = [{"label": "LUNARO", "credit": 200000.0, "equity": lunaro_equity, "investment": 300000.0, "total": 18909.26},
             {"label": "VOG", "credit": 300000.0, "equity": 258753.24, "investment": 20000.0, "total": -61246.76}]
    clients = {"lines": [{"label": "LUNARO", "accounts": 19, "credit": 1795000.0, "equity": 1810536.82, "balance": 15536.82}],
               "total": {"accounts": 19, "credit": 1795000.0, "equity": 1810536.82, "balance": balance}, "other": {}, "at": None, "live": False}
    return {"lp": {"lines": lines, "total": {"credit": 500000.0, "equity": 777662.5, "investment": 320000.0, "total": -42337.5}, "saved_on": date(2026, 12, 23)}, "clients": clients, "net": net}


class Base(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        o = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        o.enable()
        self.addCleanup(o.disable)


class RecordTests(Base):
    now = datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc)

    def test_a_finished_complete_day_is_kept_once_and_not_replaced_without_force(self):
        d = date(2026, 12, 23)
        self.assertIn("kept (net profit 66,435.97)", abook_days.save_day(d, {}, self.now, sheet=sheet()))
        rec = abook_days.record_for(d)
        self.assertEqual((rec["net"], rec["lp"][0]["credit"], rec["client_total"]["balance"]), (66435.97, 200000.0, -43089.78))
        self.assertIn("kept already", abook_days.save_day(d, {}, self.now, sheet=sheet(net=1.0)))
        self.assertEqual(abook_days.record_for(d)["net"], 66435.97)
        abook_days.save_day(d, {}, self.now, force=True, sheet=sheet(net=1.0))
        self.assertEqual(abook_days.record_for(d)["net"], 1.0)

    def test_a_day_not_over_or_not_complete_is_not_kept(self):
        self.assertIn("not over", abook_days.save_day(date(2026, 12, 24), {}, self.now, sheet=sheet()))
        self.assertIn("not kept, the net profit is not known", abook_days.save_day(date(2026, 12, 23), {}, self.now, sheet={**sheet(), "net": None, "clients": None}))
        self.assertIsNone(abook_days.record_for(date(2026, 12, 23)))

    def test_the_collector_keeps_records_only_when_switched_on(self):
        self.assertEqual(abook_days.auto_records({}, self.now), "off")
        with mock.patch.object(abook_days, "sheet_for", return_value=sheet()):
            text = abook_days.auto_records({"ABOOK_AUTO_RECORD": "1"}, self.now)
        self.assertIn("2026-12-23: kept", text)
        self.assertIsNotNone(abook_days.record_for(date(2026, 12, 23)))

    def test_new_figures_from_the_team_make_a_kept_day_again(self):
        d = date(2026, 12, 23)
        abook_days.save_day(d, {}, self.now, sheet=sheet())
        with mock.patch.object(abook_days, "sheet_for", return_value=sheet(net=70000.0)):
            abook_days.refresh_if_kept(d)
            abook_days.refresh_if_kept(date(2026, 12, 20))              # no record there: nothing is made
        self.assertEqual(abook_days.record_for(d)["net"], 70000.0)
        self.assertIsNone(abook_days.record_for(date(2026, 12, 20)))


class CheckAndHistoryTests(Base):
    def test_the_check_shows_a_gap_over_one_dollar_as_red_with_both_numbers_and_a_small_one_not(self):
        rec = abook_days.make_record(date(2026, 12, 23), sheet())
        fresh = sheet(lunaro_equity=518909.76, balance=-43092.00)           # LUNARO equity 0.50 away, client balance total 2.22 away
        rows = abook_days.check_record(rec, fresh)
        by = {(r["side"], r["label"], r["field"]): r for r in rows}
        self.assertFalse(by[("LP side", "LUNARO", "equity")]["red"])
        red = by[("Client side", "Total", "balance")]
        self.assertEqual((red["red"], red["saved"], red["now"], red["diff"]), (True, -43089.78, -43092.0, -2.22))
        self.assertEqual(sum(1 for r in rows if r["red"]), 1)

    def test_a_figure_that_is_missing_on_one_side_is_red(self):
        rec = abook_days.make_record(date(2026, 12, 23), sheet())
        fresh = sheet()
        fresh["clients"] = None
        fresh["net"] = None
        by = {(r["side"], r["label"], r["field"]): r for r in abook_days.check_record(rec, fresh)}
        self.assertTrue(by[("Client side", "Total", "balance")]["red"])
        self.assertTrue(by[("Net profit", "Net profit", "net")]["red"])
        self.assertFalse(by[("LP side", "VOG", "equity")]["red"])

    def test_history_lists_days_newest_first_with_pending_and_company(self):
        abook_days.save_day(date(2026, 12, 23), {}, datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc), sheet=sheet())
        abook_sheet.save_pending(date(2026, 12, 23), 50425.47, by="boss")
        h = abook_days.history(3, date(2026, 12, 24))
        self.assertEqual([r["day"] for r in h["rows"]], [date(2026, 12, 23), date(2026, 12, 22), date(2026, 12, 21)])
        first = h["rows"][0]
        self.assertEqual((first["company"], first["pending"]["by"], h["kept"]), (16010.5, "boss", 1))
        self.assertIsNone(h["rows"][1]["rec"])

    def test_the_entered_by_and_time_are_kept_for_pending_and_the_team_figures(self):
        d = date(2026, 12, 23)
        abook_sheet.save_pending(d, 5.0, by="anna")
        abook_sheet.save_inputs(d, {"VOG": 20000.0}, {}, by="boss")
        info = abook_sheet.pending_info(d)
        stated = abook_sheet.inputs_for(d, {})
        self.assertEqual((info["by"], info["amount"], stated["by"]), ("anna", 5.0, "boss"))
        self.assertIsNotNone(info["at"])
        self.assertIsNotNone(stated["at"])
        abook_sheet.save_pending(d, None)
        self.assertIsNone(abook_sheet.pending_info(d)["by"])


class PagesAndCommandTests(Base):
    def setUp(self):
        super().setUp()
        user = get_user_model().objects.create_user(username="boss", password="x", is_staff=True, is_superuser=True)
        self.c = Client()
        self.c.force_login(user)
        abook_days.save_day(date(2026, 12, 23), {}, datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc), sheet=sheet())
        abook_sheet.save_pending(date(2026, 12, 23), 50425.47, by="boss")

    def test_the_history_page_lists_the_kept_day_with_net_profit_and_company_pl_and_links_to_the_sheet(self):
        html = self.c.get("/reports/lp/abook/history/?n=7").content.decode()
        self.assertIn("66,435.97", html)
        self.assertIn("16,010.50", html)
        self.assertIn("/reports/lp/abook/?day=2026-12-23", html)

    def test_the_check_page_marks_red_rows(self):
        with mock.patch.object(abook_days, "sheet_for", return_value=sheet(balance=-43092.0)):
            html = self.c.get("/reports/lp/abook/check/?day=2026-12-23").content.decode()
        self.assertIn("abook-check-result", html)
        self.assertIn("1 figure differs", html)
        self.assertIn("-43,092.00", html)

    def test_the_command_can_show_without_keeping_and_keep_with_a_check(self):
        out = StringIO()
        with mock.patch.object(abook_days, "sheet_for", return_value=sheet()):
            call_command("abook_record", "--days", "2026-12-22", "--show", stdout=out)
            self.assertIsNone(abook_days.record_for(date(2026, 12, 22)))
            call_command("abook_record", "--days", "2026-12-22", stdout=out)
        self.assertIsNotNone(abook_days.record_for(date(2026, 12, 22)))
        self.assertIn("check against MT5 now: every figure within 1.00 USD", out.getvalue())
