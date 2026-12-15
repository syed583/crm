"""Commission, swap and fees of All MT5 accounts against MT5's Summary report: one account that matches and one of each difference."""

import io
import zipfile
from datetime import date
from unittest import mock
from xml.sax.saxutils import escape

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from clients import summary_check
from clients.models import AuditLog, TradingAccount
from mt5.manager_service import _FAKE_ACCOUNTS
from mt5.period import blank

HEAD = ["Login", "Name", "Deposit", "Commission", "Fee", "Swap", "CCY"]
ACCOUNTS = [["7001", "All Same", "10.00", "-60.00", "-1.00", "12.50", "USD"],
            ["7002", "Commission Off", "0.00", "-242.52", "0.00", "0.00", "USD"],
            ["7003", "Swap Off", "0.00", "0.00", "0.00", "-1 000.00", "USD"],          # MT5 may write thousands with a space
            ["7004", "Fee Off", "0.00", "0.00", "-3.00", "0.00", "USD"]]
OURS = {7001: {"commission": -60.0, "swap": 12.5, "fees": -1.0}, 7002: {"commission": -60.0, "swap": 0.0, "fees": 0.0},
        7003: {"commission": -0.4, "swap": -990.0, "fees": 0.0}, 7004: {"commission": 0.0, "swap": 0.0, "fees": 0.0}}


def report(rows=ACCOUNTS, head=HEAD, title="for 'real*' from '2026.09.01' to '2026.12.12'") -> bytes:
    """A spreadsheet like MT5's Summary report."""
    table = [["Trades\\Summary"], [title], head, *rows, ["Total", "", "10.00", "-302.52", "-4.00", "-987.50", "USD"]]
    body = "".join(f'<row r="{n}">' + "".join(f'<c r="{chr(65 + i)}{n}" t="inlineStr"><is><t>{escape(v)}</t></is></c>' for i, v in enumerate(row)) + "</row>"
                   for n, row in enumerate(table, 1))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{body}</sheetData></worksheet>')
    return out.getvalue()


class CompareTests(SimpleTestCase):
    def test_the_report_is_read_without_its_total_line(self):
        found = summary_check.read_summary(io.BytesIO(report()), "s.xlsx")
        self.assertEqual((found["mask"], found["start"], found["end"]), ("real*", date(2026, 9, 1), date(2026, 12, 12)))
        self.assertEqual(sorted(found["accounts"]), [7001, 7002, 7003, 7004])
        self.assertEqual(found["accounts"][7003]["swap"], -1000.0)

    def result(self):
        found = summary_check.read_summary(io.BytesIO(report()), "s.xlsx")
        return summary_check.compare(found["accounts"], OURS, {})

    def flags(self, login):
        return [r["key"] for r in self.result()["rows"] if r["login"] == login]

    def test_a_matching_account_has_no_flag(self):
        self.assertEqual(self.flags(7001), [])

    def test_a_commission_difference_is_flagged_with_its_label_and_note(self):
        row, = [r for r in self.result()["rows"] if r["login"] == 7002]
        self.assertEqual((row["key"], row["mt5"], row["summary"], row["diff"]), ("commission", -60.0, -242.52, 182.52))
        self.assertEqual(row["flag"], "Needs review: commission vs other entry")
        self.assertEqual(row["note"], "Confirm in MT5 deal history whether this is a commission charge or a correction.")

    def test_a_swap_difference_is_flagged_in_swap_not_commission(self):
        self.assertEqual(self.flags(7003), ["swap"])

    def test_a_fee_difference_is_flagged_in_fees(self):
        self.assertEqual(self.flags(7004), ["fees"])

    def test_each_total_difference_is_the_sum_of_the_flagged_amounts_within_the_threshold(self):
        totals = {t["key"]: t for t in self.result()["totals"]}
        self.assertEqual({k: (t["diff"], t["flagged"]) for k, t in totals.items()}, {"commission": (182.12, 182.52), "swap": (10.0, 10.0), "fees": (3.0, 3.0)})
        for total in totals.values():
            self.assertLessEqual(abs(total["diff"] - total["flagged"]), summary_check.THRESHOLD)

    def test_the_note_by_other_is_for_the_commission_accounts_the_total_counts(self):
        self.assertEqual(summary_check.other_notes(self.result(), {7002, 7003, 7004}), ["Includes 182.52 for login 7002 pending review."])
        self.assertEqual(summary_check.other_notes(self.result(), {7003}), [])
        many = {"rows": [{"key": "commission", "login": n, "diff": 1.0} for n in range(1, 8)]}
        self.assertEqual(summary_check.other_notes(many, set(range(1, 8))), ["Includes 7.00 for 7 logins pending review."])

    def test_another_file_is_refused_with_words(self):
        for content in (b"not a spreadsheet", report(head=["Deal", "ID"]), report(title="Deals"), report(title="for 'real*' from '2020.01.01' to '2026.12.12'")):
            with self.assertRaises(summary_check.ReconcileError):
                summary_check.read_summary(io.BytesIO(content), "x.xlsx")

    def test_the_group_mask(self):
        self.assertTrue(summary_check.in_mask("real\\MX\\A", "real*"))
        self.assertFalse(summary_check.in_mask("demo\\A", "real*"))
        self.assertFalse(summary_check.in_mask("real\\test\\A", "real*,!real\\test*"))


class PageTests(TestCase):
    def setUp(self):
        get_user_model().objects.create_superuser("boss", "boss@x.io", "p" * 12)
        self.client.login(username="boss", password="p" * 12)
        cache.clear()
        for login, figures in OURS.items():
            _FAKE_ACCOUNTS[login] = {"name": f"Account {login}", "email": "", "group": "real\\T\\T-A", "leverage": 100, "balance": 50.0, "credit": 0.0, "deals": []}
            self.addCleanup(_FAKE_ACCOUNTS.pop, login, None)
        self.addCleanup(cache.clear)

    def figures(self):
        return ({n: {**blank(), **figures} for n, figures in OURS.items()}, "")

    def read_period(self):
        """What mt5.period.read_period gives: this test's own figures, and the balance changes of the fake MT5 as they are."""
        from datetime import timedelta
        from mt5.period import changes_after

        def read(start, end, until=None):
            figs, err = self.figures()
            after_end, e1 = changes_after(end, until)
            after_open, e2 = changes_after(start - timedelta(days=1), until)
            return figs, after_end, after_open, err or e1 or e2
        return mock.MagicMock(side_effect=read)

    def post(self, content):
        with mock.patch("mt5.period.read_period", self.read_period()) as read, mock.patch("mt5.period.figures", return_value=self.figures()):
            page = self.client.post(reverse("staff_mt5_users"), {"summary": SimpleUploadedFile("Summary.xlsx", content)})
        return page, read

    def test_the_block_and_flags_show_for_the_reports_dates_and_no_figure_is_moved(self):
        before = (TradingAccount.objects.count(), AuditLog.objects.filter(action__startswith="account").count())
        page, read = self.post(report())
        self.assertEqual(read.call_args.args, (date(2026, 9, 1), date(2026, 12, 12)))
        self.assertEqual(page.context["period"], (date(2026, 9, 1), date(2026, 12, 12)))
        for text in ("MT5 accounts export", "MT5 summary report", "Needs review: commission vs other entry", "-242.52", "182.52",
                     "Includes 182.52 for login 7002 pending review."):
            self.assertContains(page, text)
        self.assertEqual([(r["login"], r["key"]) for r in page.context["summary"]["rows"]], [(7002, "commission"), (7003, "swap"), (7004, "fees")])
        self.assertEqual(page.context["totals"]["period_commission"], -120.4)          # still the page's own commission, not the report's
        self.assertEqual((TradingAccount.objects.count(), AuditLog.objects.filter(action__startswith="account").count()), before)

    def test_without_a_report_there_is_no_flag_and_no_note(self):
        with mock.patch("mt5.period.read_period", self.read_period()):
            page = self.client.get(reverse("staff_mt5_users"), {"from": "2026-09-01", "to": "2026-12-12"})
        self.assertContains(page, "Commission reconciliation")
        self.assertNotContains(page, "pending review")
        self.assertNotContains(page, "Needs review")

    def test_a_wrong_file_shows_why_and_the_page_still_opens(self):
        page, _ = self.post(b"hello")
        self.assertContains(page, "this is not an Excel")
        self.assertNotContains(page, "pending review")
