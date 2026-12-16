"""The Settlement page's group box: pick an MT5 group and dates, read the shares (partner / A-book to the LP / ours) and the last withdrawals.
It only reads. The numbers are the ones of the B-book split table on All MT5 accounts (same fake MT5 accounts as that page's tests)."""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import group_settlement
from clients.models import BookGroupSplit, ServerOperation
from clients.tests import test_books_reconcile as recon
from clients.tests.test_settlement import person
from core.models import ROLE_SETTLEMENT


DAY = recon.DAY


@override_settings(CRM_MT5_FAKE="1")
class GroupBoxTests(TestCase):
    partner, run_of = recon.BooksAndReconcileTests.partner, recon.BooksAndReconcileTests.run_of      # helpers borrowed as they are (the class itself is not imported to be run twice)

    def setUp(self):
        recon.BooksAndReconcileTests.setUp(self)                       # the same fake MT5 accounts and groups as the All MT5 accounts tests
        self.settler = person("sam", ROLE_SETTLEMENT)
        self.client.force_login(self.settler)
        self.url = reverse("settlement")
        self.b, self.a = self.groups["B"], self.groups["A"]

    def box(self, group, start=DAY, end=DAY):
        return self.client.get(self.url, {"group": group, "gfrom": start, "gto": end})

    def op(self, login, amount="30", a_pct="25", action="settle_dr", ok=True):
        return ServerOperation.objects.create(login=login, action=action, amount=Decimal(amount), reference="slip 1", a_pct=Decimal(a_pct), ok=ok, actor=self.settler)

    # ---------------------------------------------------------------- the page and its box

    def test_the_page_has_the_group_box_and_lists_the_live_groups(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'id="group-box"')
        self.assertContains(page, "Show group")
        names = [g["name"] for g in page.context["group_choices"]]
        self.assertIn(self.b, names)
        self.assertIn(self.a, names)
        self.assertIsNone(page.context["gbox"])

    def test_only_the_desk_login_sees_it(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url, {"group": self.b}).status_code, 302)
        self.client.force_login(get_user_model().objects.get(username="boss"))
        self.assertEqual(self.client.get(self.url, {"group": self.b}).status_code, 302)        # the Owner's CRM login is not the desk's

    # ---------------------------------------------------------------- the shares

    def test_no_split_saved_says_so_and_does_not_divide(self):
        box = self.box(self.b).context["gbox"]
        self.assertEqual(box["error"], "")
        self.assertEqual((box["split"]["status"], box["split"]["note"], box["split"]["result"]), ("none", "No split set", -24.0))
        self.assertContains(self.box(self.b), "No split set")

    def test_the_owners_split_for_the_group_divides_the_result_to_the_cent(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=Decimal("0"), a_pct=Decimal("30"), b_pct=Decimal("70"))
        page = self.box(self.b)
        sp = page.context["gbox"]["split"]
        self.assertEqual((sp["status"], sp["source"]), ("set", "group"))
        self.assertEqual((sp["c_amt"], sp["a_amt"], sp["b_amt"]), (0.0, -7.2, -16.8))             # clients lost 24.00: 7.20 passed to the LP, 16.80 ours
        self.assertEqual(round(sp["c_amt"] + sp["a_amt"] + sp["b_amt"], 2), sp["result"])
        self.assertContains(page, 'id="group-split"')
        self.assertContains(page, "Split typed for this group by the Owner")
        self.assertContains(page, "-7.20")

    def test_the_same_numbers_as_the_all_mt5_accounts_page(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=Decimal("20"), a_pct=Decimal("30"), b_pct=Decimal("50"))
        mine = self.box(self.b).context["gbox"]["split"]
        self.client.force_login(get_user_model().objects.get(username="boss"))
        sheet = self.client.get(reverse("staff_mt5_users"), {**self.params, "book": "b"}).context["book_view"]["split"]
        theirs = {r["group"]: r for r in sheet["rows"]}[self.b]
        for key in ("c", "a", "b", "result", "c_amt", "a_amt", "b_amt", "our_pl"):
            self.assertEqual(mine[key], theirs[key], key)

    def test_a_partners_saved_split_is_used_when_the_owner_typed_none(self):
        self.partner("SPLIT001", [881102, 881107, 881109], "50", "10", "40")
        page = self.box(self.b)
        sp = page.context["gbox"]["split"]
        self.assertEqual((sp["status"], sp["source"], sp["a"]), ("set", "partner", 10.0))
        self.assertContains(page, "Partner settlement run")

    def test_an_a_book_group_says_its_result_goes_to_the_provider(self):
        box = self.box(self.a).context["gbox"]
        self.assertIsNone(box["split"])
        self.assertIsNotNone(box["a_side"])
        self.assertContains(self.box(self.a), "passed to the liquidity provider in full")

    # ---------------------------------------------------------------- the last withdrawal

    def test_the_last_withdrawal_of_the_group_is_shown_with_its_a_book_percent(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=Decimal("0"), a_pct=Decimal("30"), b_pct=Decimal("70"))
        self.op(881102, "10", "30")
        self.op(881107, "40", "25")
        page = self.box(self.b)
        w = page.context["gbox"]["withdrawals"]
        self.assertEqual((w["newest"].login, w["newest"].amount, w["newest"].a_pct), (881107, Decimal("40.00"), Decimal("25.00")))
        self.assertEqual(len(w["last"]), 2)
        self.assertEqual(w["in_dates"], Decimal("50.00"))
        self.assertTrue(page.context["gbox"]["a_pct_differs"])                                    # typed 25, the group says 30
        self.assertContains(page, 'id="group-withdrawals"')
        self.assertContains(page, "it is not the same")

    def test_a_withdrawal_with_the_same_percent_is_not_flagged(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=Decimal("0"), a_pct=Decimal("30"), b_pct=Decimal("70"))
        self.op(881102, "10", "30")
        self.assertFalse(self.box(self.b).context["gbox"]["a_pct_differs"])

    def test_other_groups_additions_and_failed_withdrawals_are_not_counted(self):
        self.op(881101, "99", "5")                                          # an account of the A-book group
        self.op(881102, "20", "5", action="settle_cr")                      # money added, not withdrawn
        self.op(881102, "15", "5", ok=False)                                # refused by MT5
        page = self.box(self.b)
        self.assertEqual(page.context["gbox"]["withdrawals"]["last"], [])
        self.assertContains(page, "No withdrawal has been made on this group")

    # ---------------------------------------------------------------- care

    def test_a_group_that_is_not_in_the_list_gives_a_plain_message(self):
        page = self.box("real\\Nope")
        self.assertEqual(page.context["gbox"]["error"], "Choose one of the groups in the list.")
        self.assertContains(page, "Choose one of the groups in the list.")

    def test_dates_the_wrong_way_round_or_over_a_year_are_refused(self):
        self.assertEqual(self.box(self.b, "2026-12-10", "2026-12-01").context["gbox"]["error"], "The first day is after the last day.")
        self.assertIn("less than a year", self.box(self.b, "2024-01-01", "2026-12-01").context["gbox"]["error"])

    def test_empty_dates_mean_this_month_so_far(self):
        start, end, problem = group_settlement.parse_dates("", "", date(2026, 12, 16))
        self.assertEqual((start, end, problem), (date(2026, 12, 1), date(2026, 12, 16), ""))

    def test_it_only_reads(self):
        before = ServerOperation.objects.count()
        self.box(self.b)
        self.box(self.a)
        self.assertEqual(ServerOperation.objects.count(), before)
