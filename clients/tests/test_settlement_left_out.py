"""The settlement table drops no account without a word: every account of the MT5 server is a line of the table or is listed with the reason it is not
(a filter, a non-USD account, a demo account or one marked as demo, an account opened after the last day). The MT5 Summary report is compared with the
table by login: an account only in the report says why, an account only in the table is shown with its figures. Read only: nothing is written to MT5."""

import csv
import io
import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients import summary_check
from clients.models import DemoMark
from clients.tests import make_owner
from clients.tests.test_books_reconcile import DAY, NOW, trade
from clients.tests.test_summary_check import report
from mt5.manager_service import _FAKE_ACCOUNTS
from mt5.models import GroupMapping, MT5Group

HEAD = ["Login", "Name", "Deposit", "Commission", "Fee", "Swap", "Profit", "CCY"]
TOMORROW = NOW + 3 * 86400


def make(login, group, balance, deals=(), registration=0):
    _FAKE_ACCOUNTS[login] = {"name": f"Account {login}", "email": "", "group": group, "leverage": 100, "balance": balance, "credit": 0.0, "deals": list(deals),
                             "registration": registration}


@override_settings(CRM_MT5_FAKE="1")
class SettlementLeftOutTests(TestCase):
    def setUp(self):
        cache.clear()
        saved = dict(_FAKE_ACCOUNTS)
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        groups = {}
        for key, name, kind, book, ccy in (("real", "real\\L\\L-A\\L-USD-A", "live", "A", "USD"), ("demo", "demo\\L\\L-USD", "demo", "", "USD"),
                                           ("eur", "real\\L\\L-A\\L-EUR-A", "live", "A", "EUR")):
            g = MT5Group.objects.create(name=name, currency=ccy)
            m, _ = GroupMapping.objects.get_or_create(group=g)
            m.kind, m.book = kind, book
            m.save()
            groups[key] = name
        make(881201, groups["real"], 1095.0, [trade(1, 100.0, -2.0, -3.0, lp=True)])        # trades in the day: in the table
        make(881202, groups["real"], 0.0)                                                    # nothing at all, balance 0: still a line of the table
        make(881203, groups["real"], 0.0, registration=TOMORROW)                             # opened after the last day: left out, and the page says so
        make(881204, groups["real"], 0.0)                                                    # marked as demo by the Owner
        make(881205, groups["demo"], 100.0)                                                  # a demo group
        make(881206, groups["eur"], 100.0)                                                   # a euro account
        DemoMark.objects.create(login=881204, note="coverage")
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        self.params = {"from": DAY, "to": DAY}

    def page(self, **more):
        return self.client.get(reverse("staff_mt5_users"), {**self.params, **more})

    def test_every_account_is_a_line_of_the_table_or_is_listed_with_its_reason(self):
        st = self.page().context["settlement"]
        in_table = {x["login"] for x in st["rows"]}
        left = {x["login"]: x for x in st["left_out"]}
        self.assertEqual(in_table, {881201, 881202})                       # an account with no activity and a balance of 0 is not dropped
        self.assertEqual(set(left), {881203, 881204, 881205, 881206})
        self.assertEqual(len(in_table) + len(left), st["server_accounts"])
        self.assertEqual(st["server_accounts"], len(_FAKE_ACCOUNTS))
        self.assertEqual({k: v["code"] for k, v in left.items()}, {881203: "after", 881204: "demo", 881205: "demo", 881206: "currency"})
        self.assertIn("after the last day", left[881203]["reason"])
        self.assertIn("marked as demo by the Owner", left[881204]["reason"])
        self.assertIn("demo group", left[881205]["reason"])
        self.assertIn("EUR account", left[881206]["reason"])

    def test_the_total_line_is_still_the_sum_of_the_lines(self):
        st = self.page().context["settlement"]
        for k in ("gross", "swap", "commission", "open", "close", "result"):
            self.assertEqual(st["total"][k], round(sum(x[k] for x in st["rows"]), 2), k)
        self.assertEqual(st["total"]["gross"], 100.0)                       # the left-out accounts add nothing to it

    def test_the_page_names_the_accounts_that_are_left_out(self):
        html = self.page().content.decode()
        self.assertIn('id="left-out"', html)
        for login in (881203, 881204, 881205, 881206):
            self.assertRegex(html, rf'<tr data-code="\w+"><td>{login}</td>')
        self.assertNotRegex(html, r'<tr data-code="\w+"><td>881201</td>')

    def test_an_account_hidden_by_a_filter_is_named_too(self):
        st = self.page(q="881201").context["settlement"]
        self.assertEqual([x["login"] for x in st["rows"]], [881201])
        left = {x["login"]: x for x in st["left_out"]}
        self.assertEqual(left[881202]["code"], "filter")
        self.assertEqual(len(st["rows"]) + len(left), st["server_accounts"])

    def test_the_demo_box_brings_the_demo_accounts_into_the_table(self):
        st = self.page(type="demo").context["settlement"]
        self.assertTrue({881204, 881205} <= {x["login"] for x in st["rows"]})
        self.assertNotIn(881204, {x["login"] for x in st["left_out"]})

    def test_the_csv_lists_the_left_out_accounts_under_the_total(self):
        r = self.page(export="settlement")
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        total = [i for i, x in enumerate(rows) if x and x[0] == "TOTAL"][0]
        self.assertEqual(rows[total][1], "2 account(s)")
        left = [x for x in rows if x and x[0] == "Left out"]
        self.assertEqual(sorted(x[1] for x in left), ["881203", "881204", "881205", "881206"])
        self.assertTrue(all(x[3] for x in left), "each line gives its reason")
        accounts = [x for x in rows if x and x[0] == "Accounts"][0]
        self.assertIn("6 on the MT5 server = 2 in the table + 4 left out", accounts[1])
        self.assertEqual(sum(1 for x in rows[:total] if x and x[0].isdigit()), 2)

    # ---------------------------------------------------------------- what the liquidity provider's accounts show for the same dates

    def lp_setup(self):
        from datetime import date
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from mt5 import coverage_eod
        from mt5.tests.test_coverage_eod import ENV, TwoTerminals
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        override = override_settings(COVERAGE_EOD_DIR=tmp.name)
        override.enable()
        self.addCleanup(override.disable)
        patcher = mock.patch.dict("os.environ", ENV, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        day = date.fromisoformat(DAY)
        return coverage_eod, ENV, TwoTerminals, day, Path(tmp.name)

    def test_the_books_block_shows_what_the_coverage_accounts_say_for_the_same_dates(self):
        coverage_eod, env, TwoTerminals, day, store = self.lp_setup()
        coverage_eod.period_figures(day, day, api=TwoTerminals(), environ=env)                    # the collector kept these dates
        r = self.page()
        lp = r.context["lp_costs"]
        ok = [x for x in lp["rows"] if x["ok"]]
        self.assertEqual(len(ok), 1)
        self.assertContains(r, 'id="lp-costs"')
        self.assertContains(r, 'id="lp-costs-total"')
        self.assertContains(r, "What we pay the liquidity provider")
        self.assertEqual(lp["totals"]["closing_balance"], ok[0]["closing_balance"])
        self.assertContains(r, "Withdrawals")
        self.assertContains(r, 'id="lp-costs-check"')
        self.assertEqual((ok[0]["gap"], lp["totals"]["gap"]), (0.0, 0.0))               # start + deposits - withdrawals + other + net result = end
        self.assertContains(r, "It adds up for every account")
        self.assertNotContains(r, "s3cretPW")

    def test_dates_the_collector_has_not_kept_are_asked_for_and_the_page_never_starts_mt5(self):
        coverage_eod, env, TwoTerminals, day, store = self.lp_setup()
        term = TwoTerminals()
        with mock.patch("mt5.coverage.read", side_effect=AssertionError("the accounts page must not start MT5")):
            r = self.page()
        self.assertContains(r, "not kept yet")
        self.assertTrue(list((store / "requests").glob("*.json")))
        self.assertEqual(term.calls, [])

    def test_no_coverage_account_means_no_block(self):
        with mock.patch.dict("os.environ", {}, clear=False), mock.patch("mt5.coverage.configured", return_value=([], [])):
            r = self.page()
        self.assertIsNone(r.context["lp_costs"])
        self.assertNotContains(r, 'id="lp-costs"')

    # ---------------------------------------------------------------- the Summary report against the table

    def post(self, rows):
        upload = SimpleUploadedFile("s.xlsx", report(rows, HEAD, f"for 'real*' from '{DAY.replace('-', '.')}' to '{DAY.replace('-', '.')}'"))
        return self.client.post(reverse("staff_mt5_users"), {"summary": upload})

    def test_an_account_only_in_the_report_says_why_and_one_only_in_the_table_shows_its_figures(self):
        r = self.post([["881201", "Account 881201", "0", "-3.00", "0", "-2.00", "100.00", "USD"],
                       ["881203", "Account 881203", "0", "0", "0", "0", "0", "USD"],             # in the report, opened after the last day
                       ["881299", "Not on the server", "0", "0", "0", "0", "0", "USD"]])         # in the report, unknown here
        check = r.context["summary"]["logins"]
        self.assertEqual((check["report"], check["table"], check["both"], check["match"]), (3, 2, 1, False))
        only_report = {x["login"]: x["reason"] for x in check["only_report"]}
        self.assertEqual(set(only_report), {881203, 881299})
        self.assertIn("after the last day", only_report[881203])
        self.assertIn("not on the MT5 server", only_report[881299])
        only_table, = check["only_table"]
        self.assertEqual((only_table["login"], only_table["gross"], only_table["swap"], only_table["commission"], only_table["close"]), (881202, 0.0, 0.0, 0.0, 0.0))
        html = r.content.decode()
        self.assertIn('id="logins-check"', html)
        self.assertIn('id="only-in-report"', html)
        self.assertIn('id="only-in-settlement"', html)

    def test_when_both_have_the_same_logins_the_check_says_so(self):
        r = self.post([["881201", "A", "0", "-3.00", "0", "-2.00", "100.00", "USD"], ["881202", "B", "0", "0", "0", "0", "0", "USD"]])
        check = r.context["summary"]["logins"]
        self.assertTrue(check["match"])
        self.assertContains(r, "Every login is in both.")


class LoginsFunctionTests(SimpleTestCase):
    """The case of the 14 to 17 Dec report: 305 logins in the report, 303 in the table. Three are only in the report, one (250157) only in the table."""

    def test_three_only_in_the_report_and_one_only_in_the_table(self):
        report_accounts = {n: {"name": f"n{n}"} for n in (*range(1, 303), 151140, 250073, 300011)}
        table = [{"login": n, "name": f"n{n}", "book": "A-book", "group": "g", "deposits": 0.0, "withdrawals": 0.0, "gross": 0.0, "swap": 0.0, "commission": 0.0, "lots": 0.0,
                  "open": 0.0, "close": 0.0, "result": 0.0} for n in range(1, 303)]
        table.append({**table[0], "login": 250157, "name": "jk j", "book": "A-book", "group": "real\\BP\\BP-A\\BP-JK-USD-A", "gross": -19.08, "commission": -1.2, "lots": 0.24,
                      "close": -20.28, "result": -20.28})
        left = [{"login": 151140, "reason": "opened after the last day"}, {"login": 300011, "reason": "opened after the last day"},
                {"login": 250073, "reason": "marked as demo by the Owner (Treat accounts as demo): left out of every total unless Demo is ticked"}]
        got = summary_check.logins(report_accounts, table, left)
        self.assertEqual((got["report"], got["table"], got["both"], got["match"]), (305, 303, 302, False))
        self.assertEqual([x["login"] for x in got["only_report"]], [151140, 250073, 300011])
        self.assertTrue(all(x["reason"] for x in got["only_report"]))
        only, = got["only_table"]
        self.assertEqual((only["login"], only["name"], only["gross"], only["commission"], only["lots"], only["close"]), (250157, "jk j", -19.08, -1.2, 0.24, -20.28))
