"""The A-book sheet made by the CRM: the client side per LP from the group names, the kept daily readings, the LP side and the net profit."""

import json
from unittest import mock
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone as dj_tz

from clients.tests import make_owner
from mt5 import abook_sheet, coverage_eod

U = get_user_model()


class ParseTests(TestCase):
    def test_groups_and_investment_text(self):
        self.assertEqual(abook_sheet.parse_groups("LUNARO=SN;VOG=PR+mixed;MP=MX,BB"), [("LUNARO", [("SN", False)]), ("VOG", [("PR", True)]), ("MP", [("MX", False), ("BB", False)])])
        self.assertEqual([l for l, _ in abook_sheet.parse_groups(None)], ["LUNARO", "VOG", "MP", "SCOPE", "SGFX", "B2B"])
        self.assertEqual(abook_sheet.parse_investment("LUNARO=500,000; vog=20000;x=oops"), {"LUNARO": 500000.0, "VOG": 20000.0})


class ClientSideTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.o = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.o.enable()
        self.addCleanup(self.o.disable)
        self.rows = []
        patch = mock.patch("clients.views_staff._mt5_users_rows", side_effect=lambda: {"at": dj_tz.now(), "rows": self.rows})
        patch.start()
        self.addCleanup(patch.stop)

    def account(self, group_name, book, credit, equity, kind="live", status="active", currency="USD"):
        self.rows.append({"login": 9000 + len(self.rows), "group": group_name, "book": book, "kind": kind, "status": status, "currency": currency, "credit": credit, "equity": equity})

    def test_each_account_goes_to_the_lp_of_its_group_code_and_the_sums_are_per_lp(self):
        self.account("real\\SN\\SN-A\\SN-X-USD-A", "A", 1000.0, 900.0)
        self.account("real\\SN\\SN-A\\SN-Y-USD-A", "A", 500.0, 600.0)
        self.account("real\\PR\\PR-A\\PR-A-USD-A", "A", 300.0, 250.0)
        self.account("real\\PR\\PR-5\\PR-M-USD-5", "mixed", 50.0, 45.0)
        self.account("real\\SC\\SC-B\\SC-B-USD-B", "B", 77.0, 70.0)                 # B-book: not on the sheet
        self.account("real\\SN\\SN-A\\SN-Z-USD-A", "A", 9.0, 9.0, kind="demo")      # not live
        self.account("real\\SN\\SN-A\\SN-W-USD-A", "A", 9.0, 9.0, status="disabled")
        self.account("real\\SN\\SN-A\\SN-V-EUR-A", "A", 9.0, 9.0, currency="EUR")
        out = abook_sheet.client_lines_now({})
        self.assertEqual((out["lines"]["LUNARO"]["credit"], out["lines"]["LUNARO"]["equity"], out["lines"]["LUNARO"]["balance"], out["lines"]["LUNARO"]["accounts"]), (1500.0, 1500.0, 0.0, 2))
        self.assertEqual((out["lines"]["VOG"]["credit"], out["lines"]["VOG"]["equity"], out["lines"]["VOG"]["balance"]), (350.0, 295.0, -55.0))
        self.assertEqual(out["lines"]["SCOPE"]["accounts"], 0)
        self.assertEqual(out["other"]["accounts"], 0)

    def test_an_a_book_group_no_lp_is_given_to_is_shown_as_other_not_hidden(self):
        self.account("real\\ZZ\\ZZ-A\\ZZ-USD-A", "A", 10.0, 12.0)
        out = abook_sheet.client_lines_now({})
        self.assertEqual((out["other"]["accounts"], out["other"]["credit"], out["other"]["balance"]), (1, 10.0, 2.0))

    def test_a_whole_group_name_can_be_given_to_one_lp_in_any_book(self):
        self.account("real\\MX\\MX-SYN-SF-USD-A", "A", 70000.0, 69000.0)
        self.account("real\\MX\\MX-A\\MX-FB-15-USD-A", "A", 200000.0, 210000.0)
        env = {"COVERAGE_CLIENT_GROUPS": "B2B=real\\MX\\MX-SYN-SF-USD-A;MP=MX"}
        out = abook_sheet.client_lines_now(env)
        self.assertEqual((out["lines"]["B2B"]["credit"], out["lines"]["MP"]["credit"]), (70000.0, 200000.0))

    def test_a_past_day_is_the_first_reading_in_the_15_minutes_after_the_midnight_else_the_last_before_and_nothing_earlier_is_made_up(self):
        day = date(2026, 12, 22)
        end = coverage_eod.day_end_utc(day, 2)
        folder = Path(self.tmp.name) / "clients_snap"
        folder.mkdir(parents=True)

        def snap(name, when, credit):
            lines = {"LUNARO": {"accounts": 1, "credit": credit, "equity": credit, "balance": 0.0}}
            (folder / f"{name}.json").write_text(json.dumps({"taken_at": when.timestamp(), "lines": lines, "other": {"accounts": 0, "credit": 0.0, "equity": 0.0, "balance": 0.0}, "newest_sync": None}), encoding="utf-8")
        snap("20261222T215500", end - timedelta(minutes=5), 1.0)
        snap("20261222T220600", end + timedelta(minutes=6), 2.0)
        snap("20261222T221800", end + timedelta(minutes=18), 3.0)
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        got = abook_sheet.client_for(day, {}, now=now)
        self.assertEqual((got["lines"]["LUNARO"]["credit"], got["live"]), (2.0, False))
        self.assertIsNone(abook_sheet.client_for(date(2026, 12, 20), {}, now=now))
        self.assertTrue(abook_sheet.client_for(date(2026, 12, 24), {}, now=now)["live"])

    def test_the_collector_keeps_a_reading_and_does_not_repeat_it_within_minutes(self):
        self.account("real\\SN\\SN-A\\SN-X-USD-A", "A", 1000.0, 900.0)
        self.assertEqual(abook_sheet.save_clients({}), "saved")
        self.assertEqual(abook_sheet.save_clients({}), "read a few minutes ago")
        files = [f for f in (Path(self.tmp.name) / "clients_snap").glob("2*.json")]
        self.assertEqual(len(files), 1)
        self.assertEqual(json.loads(files[0].read_text(encoding="utf-8"))["lines"]["LUNARO"]["credit"], 1000.0)


class LpSideTests(TestCase):
    def row(self, name, equity, credit=0.0):
        return {"ok": True, "name": name, "login": 1, "currency": "USD", "closing_balance": equity, "equity": equity, "credit": credit, "floating": 0.0, "positions_count": 0,
                "excluded": 0.0, "opening_set": None}

    def test_the_lp_side_has_mt5s_equity_the_stated_investment_and_the_total_and_leaves_the_unknown_empty(self):
        rows = [self.row("LUNARO STG", 300.0), self.row("LUNARO STG", 218.0), self.row("VOG STG", 258.0, 300.0), self.row("MoneyplantFx", 211.0), self.row("SCOPE STG", 78.0),
                self.row("SGFX STG", 18.0), self.row("ANGELsky", 5.0, 5.0)]
        b2b = {"ok": True, "closing_balance": 43.0}
        env = {"LP_INVESTMENT": "LUNARO=500;VOG=20;MP=215;SCOPE=0;SGFX=20;B2B=49"}
        out = abook_sheet.lp_side(date(2026, 12, 23), rows, b2b, env)
        by = {l["label"]: l for l in out["lines"]}
        self.assertEqual([l["label"] for l in out["lines"]], ["LUNARO", "VOG", "MP", "SCOPE", "SGFX", "B2B"])
        self.assertEqual((by["LUNARO"]["equity"], by["LUNARO"]["total"]), (518.0, 18.0))
        self.assertEqual((by["VOG"]["credit"], by["VOG"]["total"]), (300.0, -62.0))
        self.assertEqual(by["B2B"]["equity"], 43.0)
        self.assertEqual(out["total"]["equity"], 1126.0)
        self.assertNotIn("ANGELsky", [l["label"] for l in out["lines"]])
        none = abook_sheet.lp_side(date(2026, 12, 23), rows, None, {})
        self.assertIsNone(none["total"]["total"])
        self.assertIsNone({l["label"]: l for l in none["lines"]}["B2B"]["equity"])

    def test_net_profit_is_the_lp_total_less_the_client_balance_total(self):
        lp = {"total": {"total": 23346.19}}
        clients = {"total": {"balance": -43089.78}}
        self.assertEqual(abook_sheet.net_profit(lp, clients), 66435.97)
        self.assertIsNone(abook_sheet.net_profit(lp, None))
        self.assertIsNone(abook_sheet.net_profit({"total": {"total": None}}, clients))


@override_settings(CRM_MT5_FAKE="1")
class PageTests(TestCase):
    def test_the_page_opens_for_a_day_with_nothing_kept_and_says_so(self):
        with TemporaryDirectory() as tmp, override_settings(COVERAGE_EOD_DIR=tmp):
            owner = make_owner(U.objects.create_user("boss", password="s" * 12, is_staff=True))
            self.client.force_login(owner)
            page = self.client.get(reverse("lp_abook"), {"day": "2026-12-01"})
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "Not kept yet for this day")
            self.assertContains(page, 'id="abook-lp-table"')
            self.assertContains(page, "COVERAGE_CLIENT_GROUPS")
            today = self.client.get(reverse("lp_abook"), {"day": str(dj_tz.localdate())})
            self.assertContains(today, 'id="abook-client-table"')
            lp_page = self.client.get(reverse("lp_eod"), {"from": "2026-12-01", "to": "2026-12-01"})
            self.assertContains(lp_page, 'id="abook-heading"')
            self.assertContains(lp_page, 'id="abook-lp-table"')
            self.assertContains(lp_page, 'id="net-equity"')               # the page's own tiles are still there
            self.assertIn("clients", lp_page.context)

    def test_a_day_with_a_kept_record_shows_it_and_who_entered_the_figures(self):
        from mt5 import abook_days
        with TemporaryDirectory() as tmp, override_settings(COVERAGE_EOD_DIR=tmp):
            owner = make_owner(U.objects.create_user("boss", password="s" * 12, is_staff=True))
            self.client.force_login(owner)
            d = date(2026, 12, 1)
            abook_sheet.save_pending(d, 5.0, by="anna")
            abook_sheet.save_inputs(d, {"VOG": 20.0}, {}, by="boss")
            lines = [{"label": "VOG", "credit": 1.0, "equity": 2.0, "investment": 3.0, "total": 4.0}]
            clients = {"lines": [{"label": "VOG", "credit": 1.0, "equity": 2.0, "balance": 1.0}], "total": {"credit": 1.0, "equity": 2.0, "balance": 1.0}}
            abook_days.save_day(d, {}, datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc), sheet={"lp": {"lines": lines, "total": {"credit": 1.0, "equity": 2.0, "investment": 3.0, "total": 4.0}, "saved_on": None}, "clients": clients, "net": 3.0})
            page = self.client.get(reverse("lp_abook"), {"day": "2026-12-01"})
            self.assertContains(page, 'id="abook-record"')
            self.assertContains(page, "Kept record of this day")
            self.assertContains(page, "Entered by anna")
            self.assertContains(page, "Entered by boss")
            lp_page = self.client.get(reverse("lp_eod"), {"from": "2026-12-01", "to": "2026-12-01"})
            self.assertContains(lp_page, "Kept record of this day")

    def test_a_non_staff_visitor_is_sent_away(self):
        self.assertNotEqual(self.client.get(reverse("lp_abook")).status_code, 200)


class CompanyPlTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.o = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.o.enable()
        self.addCleanup(self.o.disable)

    def test_company_pl_is_net_profit_less_the_pending_withdrawal_and_empty_when_either_is_unknown(self):
        self.assertEqual(abook_sheet.company_pl(66435.97, 50425.47), 16010.5)
        self.assertIsNone(abook_sheet.company_pl(None, 1.0))
        self.assertIsNone(abook_sheet.company_pl(1.0, None))

    def test_the_pending_withdrawal_is_kept_per_day_and_can_be_cleared(self):
        day = date(2026, 12, 23)
        self.assertIsNone(abook_sheet.pending_for(day))
        abook_sheet.save_pending(day, 50425.47)
        self.assertEqual(abook_sheet.pending_for(day), 50425.47)
        self.assertIsNone(abook_sheet.pending_for(date(2026, 12, 24)))
        abook_sheet.save_pending(day, None)
        self.assertIsNone(abook_sheet.pending_for(day))


@override_settings(CRM_MT5_FAKE="1")
class PendingFormTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.o = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.o.enable()
        self.addCleanup(self.o.disable)
        self.client.force_login(make_owner(U.objects.create_user("boss", password="s" * 12, is_staff=True)))

    def test_saving_a_pending_withdrawal_keeps_it_logs_it_and_shows_it_on_both_pages(self):
        from clients.models import AuditLog
        r = self.client.post(reverse("lp_abook"), {"day": "2026-12-23", "pending": "50,425.47", "back": "lp"})
        self.assertRedirects(r, f"{reverse('lp_eod')}?from=2026-12-23&to=2026-12-23", fetch_redirect_response=False)
        self.assertEqual(abook_sheet.pending_for(date(2026, 12, 23)), 50425.47)
        self.assertTrue(AuditLog.objects.filter(action="abook_pending_saved").exists())
        self.assertContains(self.client.get(reverse("lp_abook"), {"day": "2026-12-23"}), "50,425.47")
        self.assertContains(self.client.get(reverse("lp_eod"), {"from": "2026-12-23", "to": "2026-12-23"}), "50,425.47")

    def test_a_bad_amount_is_refused_and_nothing_is_kept(self):
        for bad in ("abc", "-5", "nan"):
            self.client.post(reverse("lp_abook"), {"day": "2026-12-23", "pending": bad})
            self.assertIsNone(abook_sheet.pending_for(date(2026, 12, 23)), bad)

    def test_an_empty_amount_clears_it(self):
        abook_sheet.save_pending(date(2026, 12, 23), 5.0)
        self.client.post(reverse("lp_abook"), {"day": "2026-12-23", "pending": "", "back": "abook"})
        self.assertIsNone(abook_sheet.pending_for(date(2026, 12, 23)))

    def test_a_visitor_who_is_not_staff_cannot_save(self):
        self.client.logout()
        self.client.post(reverse("lp_abook"), {"day": "2026-12-23", "pending": "5"})
        self.assertIsNone(abook_sheet.pending_for(date(2026, 12, 23)))


class NetReasonTests(TestCase):
    def line(self, label, equity, investment, total):
        return {"label": label, "credit": 0.0, "equity": equity, "investment": investment, "total": total}

    def test_the_reason_names_what_is_missing(self):
        clients = {"total": {"balance": 1.0}}
        lp = {"lines": [self.line("LUNARO", 5.0, 3.0, 2.0), self.line("B2B", None, 49500.0, None), self.line("SCOPE", 1.0, None, None)]}
        text = abook_sheet.net_reason(lp, clients)
        self.assertIn("no closing figure yet for B2B (the PrimeXM day closes at 22:00 UTC)", text)
        self.assertIn("no investment set (LP_INVESTMENT in .env) for SCOPE", text)
        self.assertEqual(abook_sheet.net_reason(lp, None), "the client side is not kept for this day")
        self.assertEqual(abook_sheet.net_reason({"lines": [self.line("A", 1.0, 1.0, 0.0)]}, clients), "")


class DailyReportsTests(TestCase):
    def users(self):
        return [{"login": 1, "group": "real\\SN\\SN-A\\SN-X-USD-A", "book": "A", "kind": "live", "status": "active", "currency": "USD", "credit": 7.0, "equity": 7.0},
                {"login": 2, "group": "real\\PR\\PR-A\\PR-X-USD-A", "book": "A", "kind": "live", "status": "active", "currency": "USD", "credit": 7.0, "equity": 7.0},
                {"login": 3, "group": "real\\SN\\SN-A\\SN-X-USD-A", "book": "A", "kind": "demo", "status": "active", "currency": "USD", "credit": 7.0, "equity": 7.0},
                {"login": 4, "group": "real\\SC\\SC-5\\SC-M-USD-5", "book": "mixed", "kind": "live", "status": "active", "currency": "USD", "credit": 0.0, "equity": 0.0}]

    def rep(self, login, y, m, d, credit, equity):
        import calendar
        from mt5.manager_service import DailyInfo
        return DailyInfo(login=login, time=calendar.timegm((y, m, d, 22, 0, 0)), balance=1.0, credit=credit, floating=0.0, equity=equity)

    def test_a_close_is_added_up_per_lp_from_each_logins_last_report_up_to_the_day(self):
        reports = [self.rep(1, 2026, 12, 20, 900.0, 950.0), self.rep(1, 2026, 12, 22, 1000.0, 1100.0),      # login 1: its 22nd report stands on the 23rd
                   self.rep(2, 2026, 12, 23, 300.0, 250.0), self.rep(2, 2026, 12, 24, 999.0, 999.0),         # login 2: the 24th report is after the day
                   self.rep(3, 2026, 12, 23, 9.0, 9.0), self.rep(99, 2026, 12, 23, 5.0, 5.0), self.rep(4, 2026, 12, 23, 0.0, 7229.21)]
        lines, other = abook_sheet.from_daily_reports(reports, self.users(), date(2026, 12, 23), {})
        self.assertEqual((lines["LUNARO"]["credit"], lines["LUNARO"]["equity"], lines["LUNARO"]["balance"], lines["LUNARO"]["accounts"]), (1000.0, 1100.0, 100.0, 1))
        self.assertEqual((lines["VOG"]["credit"], lines["VOG"]["balance"]), (300.0, -50.0))
        self.assertEqual((lines["SCOPE"]["equity"], lines["SCOPE"]["accounts"]), (7229.21, 1))          # SCOPE takes the mixed SC group too
        self.assertEqual(other["accounts"], 0)

    def test_the_command_says_how_many_logins_were_carried_from_an_earlier_day_and_changes_nothing(self):
        from io import StringIO
        from django.core.management import call_command
        reports = [self.rep(1, 2026, 12, 22, 1000.0, 1100.0), self.rep(2, 2026, 12, 23, 300.0, 250.0)]

        class Svc:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def daily_reports(self, group, a, b): return reports
        out = StringIO()
        with mock.patch("clients.views_staff._mt5_users_rows", return_value={"rows": self.users()}), mock.patch("mt5.manager_service.get_manager_service", return_value=Svc()):
            call_command("abook_daily", "--day", "2026-12-23", stdout=out)
        text = out.getvalue()
        self.assertIn("2 logins have a report up to that day (1 stamped that day, 1 carried from an earlier day)", text)
        self.assertIn("equity       1,100.00", text)
        self.assertIn("with no report in these 60 days: 1", text)          # login 4 (mixed, a real account) has none
        self.assertIn("Nothing was changed.", text)


class PastDayFromReportsTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.o = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.o.enable()
        self.addCleanup(self.o.disable)
        self.users = [{"login": 1, "group": "real\\SN\\SN-A\\SN-X-USD-A", "book": "A", "kind": "live", "status": "active", "currency": "USD", "credit": 7.0, "equity": 7.0},
                      {"login": 5, "group": "real\\MX\\MX-A\\MX-X-USD-A", "book": "A", "kind": "live", "status": "active", "currency": "USD", "credit": 70000.0, "equity": 69341.26}]
        self.reports = []
        self.calls = 0

        outer = self

        class Svc:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def daily_reports(self, group, a, b):
                outer.calls += 1
                return outer.reports
        for target, ret in (("clients.views_staff._mt5_users_rows", {"at": None, "rows": self.users}), ("mt5.manager_service.get_manager_service", Svc())):
            p = mock.patch(target, return_value=ret)
            p.start()
            self.addCleanup(p.stop)

    def rep(self, login, d, credit, equity):
        import calendar
        from mt5.manager_service import DailyInfo
        return DailyInfo(login=login, time=calendar.timegm((2026, 12, d, 22, 0, 0)), balance=1.0, credit=credit, floating=0.0, equity=equity)

    def test_a_past_day_comes_from_mt5s_reports_names_the_logins_without_one_and_is_kept(self):
        self.reports = [self.rep(1, 23, 1000.0, 1100.0)]
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        got = abook_sheet.client_for(date(2026, 12, 23), {}, now=now)
        self.assertEqual((got["source"], got["live"], got["lines"]["LUNARO"]["equity"]), ("reports", False, 1100.0))
        self.assertEqual(got["missing"], {"accounts": 1, "credit": 70000.0, "equity": 69341.26})
        again = abook_sheet.client_for(date(2026, 12, 23), {}, now=now)             # kept: MT5 is not asked again
        self.assertEqual((again["lines"]["LUNARO"]["equity"], self.calls), (1100.0, 1))

    def test_a_kept_day_made_with_another_rule_is_made_again(self):
        self.reports = [self.rep(1, 23, 1000.0, 1100.0)]
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        abook_sheet.client_for(date(2026, 12, 23), {}, now=now)
        with mock.patch.object(abook_sheet, "DEFAULT_GROUPS", "ALL=SN;OTHER=MX"):
            got = abook_sheet.client_for(date(2026, 12, 23), {}, now=now)
        self.assertEqual(([l for l in got["lines"]], self.calls), (["ALL", "OTHER"], 2))

    def test_a_day_whose_own_reports_are_not_in_yet_is_not_kept(self):
        self.reports = [self.rep(1, 22, 1000.0, 1100.0)]
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        abook_sheet.client_for(date(2026, 12, 23), {}, now=now)
        abook_sheet.client_for(date(2026, 12, 23), {}, now=now)
        self.assertEqual(self.calls, 2)

    def test_without_reports_the_saved_reading_is_the_fallback(self):
        self.reports = []
        self.assertIsNone(abook_sheet.client_for(date(2026, 12, 20), {}, now=datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)))


class LoginsListTests(TestCase):
    def test_the_command_can_list_the_logins_that_held_credit_with_group_book_and_amounts_but_no_names(self):
        import calendar
        from io import StringIO
        from django.core.management import call_command
        from mt5.manager_service import DailyInfo
        users = [{"login": 1, "name": "SECRET NAME", "email": "x@y.z", "group": "real\\MX\\MX-A\\MX-X-USD-A", "book": "A", "kind": "live", "status": "active", "currency": "USD", "credit": 5.0, "equity": 5.0},
                 {"login": 2, "group": "real\\MX\\MX-A\\MX-Y-USD-A", "book": "A", "kind": "live", "status": "active", "currency": "USD", "credit": 70000.0, "equity": 69000.0},
                 {"login": 3, "group": "real\\MX\\MX-A\\MX-Z-USD-A", "book": "A", "kind": "live", "status": "active", "currency": "USD", "credit": 0.0, "equity": 3.0}]
        reports = [DailyInfo(login=1, time=calendar.timegm((2026, 12, 23, 22, 0, 0)), balance=1.0, credit=200000.0, floating=0.0, equity=210000.0),
                   DailyInfo(login=3, time=calendar.timegm((2026, 12, 23, 22, 0, 0)), balance=1.0, credit=0.0, floating=0.0, equity=3.0)]

        class Svc:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def daily_reports(self, group, a, b): return reports
        out = StringIO()
        with mock.patch("clients.views_staff._mt5_users_rows", return_value={"rows": users}), mock.patch("mt5.manager_service.get_manager_service", return_value=Svc()):
            call_command("abook_daily", "--day", "2026-12-23", "--logins", stdout=out)
        text = out.getvalue()
        self.assertIn("  1 | real\\MX\\MX-A\\MX-X-USD-A | A | 200,000.00 | 210,000.00 | day", text)
        self.assertIn("  2 | real\\MX\\MX-A\\MX-Y-USD-A | A | 70,000.00 | 69,000.00 | NO REPORT (values now)", text)
        self.assertNotIn("  3 |", text)
        self.assertNotIn("SECRET NAME", text)
        self.assertNotIn("x@y.z", text)


class TheSheetsRuleTests(TestCase):
    """The default rule reproduces the team's sheet of 23 Dec 2026 (MT5's daily reports added up gave these lines to the cent)."""

    def acct(self, login, group, book, credit, equity):
        return {"login": login, "group": group, "book": book, "credit": credit, "equity": equity}

    def test_mp_takes_the_mx_groups_and_ampm_b2b_the_bb_and_bp_groups_and_sc_futures_and_one_login_is_left_out(self):
        rows = [self.acct(1, "real\\MX\\MX-A\\MX-FB-15-USD-A", "A", 200000.0, 207989.54),
                self.acct(2, "real\\MX\\MX-70A30B\\MX-STD-USD-70A30B", "mixed", 400.0, 562.22),
                self.acct(3, "real\\MX\\AMPM\\MX-AMPM-USD-B", "B", 10000.0, 9842.70),
                self.acct(250153, "real\\MX\\MX-SYN-SF-USD-A", "A", 70000.0, 69435.76),                 # the sheet does not count this login
                self.acct(4, "real\\MX\\MX-B\\MX-30-USD-B-CME_LM Jain", "B", 20000.0, 20011.5),       # a B-book group: not MP
                self.acct(5, "real\\BB\\BB-60A40B\\BB-RAW-USD-60A40B", "mixed", 20000.0, 2244.60),
                self.acct(6, "real\\BB\\BB-A\\BB-STD-USD-A", "A", 100.0, 100.26),
                self.acct(7, "real\\BP\\BP-A\\BP-JK-USD-A", "A", 2000.0, 1802.83),
                self.acct(8, "real\\SC\\SC-A\\SC-FUTURES-USD-A", "", 100.0, 100.0),                    # book not set, a whole group named for B2B
                self.acct(9, "real\\SC\\SC-A\\SC-10-NETT-USD-A", "A", 30000.0, 29000.0)]
        lines, other = abook_sheet.sum_by_lp(rows, abook_sheet.parse_groups(None))
        self.assertEqual((lines["MP"]["credit"], lines["MP"]["equity"], lines["MP"]["accounts"]), (210400.0, 218394.46, 3))
        self.assertEqual((lines["B2B"]["credit"], lines["B2B"]["equity"], lines["B2B"]["accounts"]), (22200.0, 4247.69, 4))
        self.assertEqual((lines["SCOPE"]["credit"], lines["SGFX"]["accounts"]), (30000.0, 0))
        self.assertEqual((other["left_out"]["logins"], other["left_out"]["accounts"], other["left_out"]["credit"]), ([250153], 1, 70000.0))
        self.assertEqual(other["accounts"], 0)


class StatedFiguresTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.o = override_settings(COVERAGE_EOD_DIR=self.tmp.name)
        self.o.enable()
        self.addCleanup(self.o.disable)

    def test_figures_saved_for_a_day_carry_to_later_days_but_not_to_earlier_ones_and_env_is_the_start(self):
        env = {"LP_INVESTMENT": "LUNARO=500000"}
        self.assertEqual(abook_sheet.inputs_for(date(2026, 12, 23), env), {"investment": {"LUNARO": 500000.0}, "credit": {}, "saved_on": None, "by": None, "at": None})
        abook_sheet.save_inputs(date(2026, 12, 23), {"LUNARO": 300000.0, "VOG": 20000.0}, {"LUNARO": 200000.0})
        got = abook_sheet.inputs_for(date(2026, 12, 25), env)
        self.assertEqual((got["investment"], got["credit"], got["saved_on"]), ({"LUNARO": 300000.0, "VOG": 20000.0}, {"LUNARO": 200000.0}, date(2026, 12, 23)))
        self.assertIsNone(abook_sheet.inputs_for(date(2026, 12, 22), env)["saved_on"])

    def test_the_stated_credit_replaces_mt5s_and_the_total_follows(self):
        abook_sheet.save_inputs(date(2026, 12, 23), {"LUNARO": 300000.0}, {"LUNARO": 200000.0})
        rows = [{"ok": True, "name": "LUNARO STG", "login": 1, "currency": "USD", "closing_balance": 518909.26, "equity": 518909.26, "credit": 0.0, "floating": 0.0, "positions_count": 0,
                 "excluded": 0.0, "opening_set": None}]
        out = abook_sheet.lp_side(date(2026, 12, 23), rows, None, {})
        line = [l for l in out["lines"] if l["label"] == "LUNARO"][0]
        self.assertEqual((line["credit"], line["investment"], line["total"]), (200000.0, 300000.0, 18909.26))

    def test_pending_and_the_figures_do_not_wipe_each_other(self):
        d = date(2026, 12, 23)
        abook_sheet.save_pending(d, 50425.47)
        abook_sheet.save_inputs(d, {"VOG": 20000.0}, {})
        self.assertEqual(abook_sheet.pending_for(d), 50425.47)
        abook_sheet.save_pending(d, None)
        self.assertIsNone(abook_sheet.pending_for(d))
        self.assertEqual(abook_sheet.inputs_for(d, {})["investment"], {"VOG": 20000.0})

    def test_the_page_form_saves_them_with_a_record_and_rejects_a_bad_number(self):
        from django.test import Client
        from django.contrib.auth import get_user_model
        U = get_user_model()
        user = U.objects.create_user(username="boss", password="x", is_staff=True, is_superuser=True)
        c = Client()
        c.force_login(user)
        with mock.patch("mt5.abook_days.refresh_if_kept") as refresh:
            r = c.post("/reports/lp/abook/", {"day": "2026-12-23", "kind": "lp", "inv_LUNARO": "300,000", "cr_LUNARO": "200000", "inv_VOG": ""})
        self.assertEqual(r.status_code, 302)
        refresh.assert_called_once_with(date(2026, 12, 23))
        got = abook_sheet.inputs_for(date(2026, 12, 23), {})
        self.assertEqual((got["investment"], got["credit"]), ({"LUNARO": 300000.0}, {"LUNARO": 200000.0}))
        self.assertEqual(abook_sheet.inputs_for(date(2026, 12, 23), {})["by"], "boss")
        c.post("/reports/lp/abook/", {"day": "2026-12-23", "kind": "lp", "inv_LUNARO": "abc"})
        self.assertEqual(abook_sheet.inputs_for(date(2026, 12, 23), {})["investment"], {"LUNARO": 300000.0})
