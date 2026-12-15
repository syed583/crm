"""The B-book breakdown of the All MT5 accounts page: one line for each pure B-book account with own money, excess loss and net credit, the checks shown
on the page, the CSV file. The figures are worked out by hand; the page tests use the eight fake MT5 accounts of test_books_reconcile plus one B-book
account that ends below zero."""

import csv
import io
from datetime import date

from django.test import SimpleTestCase

from clients import mt5_books
from clients.tests import test_books_reconcile as base          # the module, not the class: the parent's own tests are not collected twice
from mt5.manager_service import _FAKE_ACCOUNTS

PERIOD = (date(2026, 9, 1), date(2026, 12, 12))


def line(login, open_, deposits, withdrawals, gross, swap=0.0, comm=0.0, fees=0.0, other=0.0, close=None, credit_in=0.0, credit_out=0.0, mixed=False):
    result = gross + swap + comm + fees
    if close is None:
        close = open_ + deposits - withdrawals + result + other
    return {"login": login, "mixed": mixed, "open": open_, "deposits": deposits, "withdrawals": withdrawals, "gross": gross, "swap": swap, "comm_only": comm, "fees": fees,
            "other": other, "close": close, "result": result, "credit_in": credit_in, "credit_out": credit_out}


def table(*rows):
    return {"rows": list(rows), "total": {"close": round(sum(r["close"] for r in rows if not r["mixed"]), 2)}}


class BreakdownFigures(SimpleTestCase):
    def test_the_walk_check_passes_for_an_account_that_ends_below_zero(self):
        # 100 at the start and 50 in: own money 150. Trading lost 400 (380 profit, 5 swap, 15 commission), so the balance ends at 150 - 400 = -250.
        bd = mt5_books.b_breakdown(table(line(1, 100.0, 50.0, 0.0, -380.0, -5.0, -15.0, other=0.0)), PERIOD)
        x = bd["rows"][0]
        self.assertEqual((x["own"], x["result"], x["close"]), (150.0, -400.0, -250.0))
        self.assertEqual(x["walk"], 0.0)                                              # 100 + 50 - 0 + (-400) + 0 = -250 = the closing balance
        self.assertTrue(x["walk_ok"])
        self.assertTrue(x["negative"])
        self.assertEqual(x["excess"], 250.0)                                          # the loss of 400 is 250 more than the own money of 150
        self.assertEqual(x["withdrawals"], 0.0)

    def test_withdrawals_are_shown_as_negative_and_still_walk(self):
        bd = mt5_books.b_breakdown(table(line(2, 500.0, 0.0, 200.0, 20.0)), PERIOD)
        x = bd["rows"][0]
        self.assertEqual(x["withdrawals"], -200.0)
        self.assertEqual((x["own"], x["close"], x["walk"]), (300.0, 320.0, 0.0))

    def test_excess_loss_is_zero_when_the_own_money_covers_the_loss(self):
        bd = mt5_books.b_breakdown(table(line(3, 500.0, 0.0, 0.0, -80.0, 0.0, -2.0, -1.0)), PERIOD)
        x = bd["rows"][0]
        self.assertEqual((x["own"], x["result"], x["excess"], x["close"]), (500.0, -83.0, 0.0, 417.0))
        self.assertFalse(x["negative"])

    def test_a_loss_exactly_equal_to_the_own_money_has_no_excess_and_is_not_negative(self):
        bd = mt5_books.b_breakdown(table(line(4, 0.0, 1000.0, 0.0, -1000.0)), PERIOD)
        x = bd["rows"][0]
        self.assertEqual((x["excess"], x["close"], x["negative"]), (0.0, 0.0, False))

    def test_other_and_credit_are_carried_and_credit_is_not_in_the_walk(self):
        bd = mt5_books.b_breakdown(table(line(5, 0.0, 0.0, 0.0, -30.0, other=4.5, credit_in=1000.0, credit_out=250.0)), PERIOD)
        x = bd["rows"][0]
        self.assertEqual((x["own"], x["net_credit"], x["close"], x["walk"], x["excess"]), (4.5, 750.0, -25.5, 0.0, 25.5))

    def test_the_total_is_the_sum_of_the_lines_and_lines_come_largest_excess_first(self):
        t = table(line(10, 100.0, 0.0, 0.0, -20.0), line(11, 0.0, 10.0, 0.0, -60.0, credit_in=100.0), line(12, 50.0, 5.0, 25.0, -90.0, 0.0, -2.0), line(13, 20.0, 0.0, 0.0, 15.5, other=-1.25))
        bd = mt5_books.b_breakdown(t, PERIOD)
        self.assertEqual([x["login"] for x in bd["rows"]], [12, 11, 10, 13])           # excess 62 (own 30, lost 92), 50 (own 10, lost 60), then 0 and 0 by login
        for key in ("open", "deposits", "withdrawals", "gross", "swap", "commission", "other", "close", "own", "result", "excess", "net_credit", "walk"):
            self.assertAlmostEqual(bd["total"][key], round(sum(x[key] for x in bd["rows"]), 2), places=2, msg=key)
        self.assertEqual(bd["total"]["negative"], 2)

    def test_excess_total_equals_the_negative_closing_balances_and_the_checks_say_so(self):
        bd = mt5_books.b_breakdown(table(line(20, 10.0, 0.0, 0.0, -50.0), line(21, 0.0, 0.0, 0.0, -7.25), line(22, 300.0, 0.0, 0.0, 40.0)), PERIOD)
        self.assertEqual(bd["total"]["excess"], 47.25)
        self.assertEqual(bd["negatives"], 47.25)
        check = {c["id"]: c for c in bd["checks"]}
        self.assertTrue(check["excess"]["ok"])
        self.assertTrue(check["walk"]["ok"])
        self.assertTrue(bd["all_ok"])

    def test_a_line_that_does_not_add_up_is_marked_and_fails_the_check(self):
        bd = mt5_books.b_breakdown(table(line(30, 100.0, 0.0, 0.0, -10.0, close=85.0), line(31, 100.0, 0.0, 0.0, -10.0)), PERIOD)
        by = {x["login"]: x for x in bd["rows"]}
        self.assertFalse(by[30]["walk_ok"])
        self.assertEqual(by[30]["walk"], 5.0)                                          # the walk gives 90, MT5's closing balance says 85: 5.00 more than MT5
        self.assertTrue(by[31]["walk_ok"])
        check = {c["id"]: c for c in bd["checks"]}
        self.assertFalse(check["walk"]["ok"])
        self.assertIn("30", check["walk"]["text"])
        self.assertFalse(bd["all_ok"])

    def test_mixed_accounts_are_not_lines_and_explain_the_difference_to_the_block(self):
        t = table(line(40, 100.0, 0.0, 0.0, -30.0), line(41, 0.0, 0.0, 0.0, -44.0, mixed=True))
        bd = mt5_books.b_breakdown(t, PERIOD, page_net=-74.0)
        self.assertEqual([x["login"] for x in bd["rows"]], [40])
        self.assertEqual((bd["mixed"], bd["mixed_result"]), (1, -44.0))
        check = {c["id"]: c for c in bd["checks"]}
        self.assertTrue(check["result"]["ok"])
        self.assertIn("difference 44.00", check["result"]["text"])                    # -30 against -74: shown, not hidden
        self.assertIn("0.00 is left", check["result"]["text"])
        wrong = mt5_books.b_breakdown(t, PERIOD, page_net=-80.0)
        self.assertFalse({c["id"]: c for c in wrong["checks"]}["result"]["ok"])

    def test_the_balance_card_is_compared_only_when_the_page_shows_b_book_alone(self):
        t = table(line(50, 100.0, 0.0, 0.0, -30.0))
        card = {c["id"]: c for c in mt5_books.b_breakdown(t, PERIOD, page_close=70.0)["checks"]}["close_card"]
        self.assertTrue(card["ok"])
        card = {c["id"]: c for c in mt5_books.b_breakdown(t, PERIOD, page_close=71.0)["checks"]}["close_card"]
        self.assertFalse(card["ok"])
        card = {c["id"]: c for c in mt5_books.b_breakdown(t, PERIOD)["checks"]}["close_card"]
        self.assertIsNone(card["ok"])

    def test_the_csv_lines_have_the_page_column_names_a_total_and_the_checks(self):
        bd = mt5_books.b_breakdown(table(line(60, 100.0, 0.0, 20.0, -30.0)), PERIOD)
        lines = mt5_books.breakdown_csv_rows(bd, PERIOD)
        self.assertEqual(lines[0], bd["head"])
        self.assertEqual(lines[1][:4], [60, 100.0, 0.0, -20.0])                        # numbers, so a negative one is not turned into text with a quote in front
        self.assertFalse(any(isinstance(c, str) and c.startswith("'") for l in lines for c in l))
        self.assertEqual(lines[2][0], "TOTAL")
        self.assertTrue(any(str(l[0]).startswith("Check OK") for l in lines if l))


class BreakdownOnThePage(base.BooksAndReconcileTests):
    """Run on the page with fake MT5 accounts. The parent's tests are not run again: only this class's own test methods count."""

    def setUp(self):
        super().setUp()
        # a B-book account that lost more than it had: 20 at the start, trading -50, ends at -30
        _FAKE_ACCOUNTS[881110] = {"name": "Account 881110", "email": "", "group": self.groups["B"], "leverage": 100, "balance": -30.0, "credit": 0.0, "deals": [base.trade(30, -50.0)]}

    def bb(self, **more):
        return self.page(book="b", **more).context["book_view"]["breakdown"]

    def test_the_view_has_one_line_for_each_pure_b_book_account_with_the_largest_excess_first(self):
        _FAKE_ACCOUNTS[881110]["balance"] = -30.0
        bd = self.bb()
        self.assertEqual([x["login"] for x in bd["rows"]], [881110, 881102, 881107, 881109])
        x = bd["rows"][0]
        self.assertEqual((x["open"], x["own"], x["result"], x["close"], x["excess"], x["negative"], x["walk_ok"]), (20.0, 20.0, -50.0, -30.0, 30.0, True, True))
        self.assertEqual(bd["total"]["result"], -74.0)                                # -50 - 83 + 59 + 0
        self.assertEqual(bd["total"]["close"], 706.0)                                 # -30 + 417 + 309 + 10
        self.assertEqual((bd["total"]["excess"], bd["negatives"]), (30.0, 30.0))
        self.assertTrue(bd["all_ok"], [c["text"] for c in bd["checks"]])
        self.assertEqual((bd["mixed"], bd["mixed_result"]), (1, -44.0))              # the mixed account's B part: -40 - 3 - 1

    def test_the_page_shows_the_card_the_total_row_and_the_checks_and_other_views_do_not(self):
        page = self.page(book="b")
        self.assertContains(page, 'id="bbook-breakdown"')
        self.assertContains(page, 'id="bbook-total"')
        self.assertContains(page, 'data-check="walk"')
        self.assertContains(page, "Check ok:")
        self.assertNotContains(self.page(book="a"), 'id="bbook-breakdown"')
        self.assertNotContains(self.page(), 'id="bbook-breakdown"')
        card = page.content.decode().split('id="bbook-breakdown"')[1].split('id="book-table"')[0]
        self.assertNotIn("Account 8811", card)                                        # logins only: no name of any account in the breakdown

    def test_the_balance_card_is_compared_when_only_real_b_book_accounts_are_shown(self):
        bd = self.bb(type="real_b")
        card = {c["id"]: c for c in bd["checks"]}["close_card"]
        self.assertTrue(card["ok"], card["text"])
        self.assertNotIn("close_card", {c["id"] for c in self.bb(type="real")["checks"] if c["ok"]})   # all real accounts: the card holds A-book too

    def test_the_csv_download_has_the_same_column_names_and_the_total(self):
        res = self.page(book="b", export="bbreak")
        rows = self.csv_of(res)
        bd = self.bb()
        self.assertEqual(rows[0], bd["head"])
        self.assertEqual([r[0] for r in rows[1:5]], ["881110", "881102", "881107", "881109"])
        self.assertEqual(rows[5][0], "TOTAL")
        self.assertEqual(rows[5][8], "706.0")
        self.assertIn("-30.0", rows[1])                                                # the account below zero: its closing balance is written as a plain number
        self.assertFalse(any(c.startswith("'") for r in rows[:6] for c in r))
        self.assertIn("filename=\"mt5-b-book-breakdown-", res["Content-Disposition"])
        self.assertTrue(any(r and r[0] == "Check OK" for r in rows))

    def test_only_roles_that_handle_money_can_download_the_csv(self):
        from core.models import ensure_roles
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        ensure_roles()
        sales = get_user_model().objects.create_user("sale9", password="s" * 12, is_staff=True)
        sales.groups.add(Group.objects.get(name="Sales"))
        self.client.force_login(sales)
        self.assertEqual(self.page(book="b", export="bbreak").status_code, 403)


# the inherited tests belong to the parent class only
for _name in [n for n in dir(base.BooksAndReconcileTests) if n.startswith("test_")]:
    if _name not in BreakdownOnThePage.__dict__:
        setattr(BreakdownOnThePage, _name, None)
