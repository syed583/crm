"""The Settlement page's group box: pick an MT5 group and dates, read the shares (partner / A-book to the LP / ours) and the last withdrawals.
It only reads. The numbers are the ones of the B-book split table on All MT5 accounts (same fake MT5 accounts as that page's tests)."""

from datetime import date
from unittest import mock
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
        # the borrowed fixtures keep their deals in lists shared by every test; a settlement adds a deal to one, so each test works on its own copy
        own = {login: (g, opening, list(deals), shown) for login, (g, opening, deals, shown) in recon.ACCOUNTS.items()}
        patcher = mock.patch.object(recon, "ACCOUNTS", own)
        patcher.start()
        self.addCleanup(patcher.stop)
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


@override_settings(CRM_MT5_FAKE="1")
class EntrySheetTests(TestCase):
    """The accounts list under the group picker and the entry sheet that sends many rows, from any groups, in one go."""
    setUp = GroupBoxTests.setUp

    def row(self, login, way="dr", amount="10", a_pct="20", reference="slip 1", note="", group="", name="", c_pct="", pl="", pl_from="", pl_to=""):
        return {"login": login, "way": way, "amount": amount, "c_pct": c_pct, "a_pct": a_pct, "reference": reference, "note": note, "group": group, "name": name,
                "pl": pl, "pl_from": pl_from, "pl_to": pl_to}

    def send(self, rows, nonce=None, sheet_logins=None):
        nonce = nonce or self.client.get(self.url).context["sheet_nonce"]
        data = {"nonce": nonce}
        if sheet_logins is not None:
            data["sheet_logins"] = sheet_logins
        for key in ("login", "way", "amount", "c_pct", "a_pct", "reference", "note", "group", "name", "pl", "pl_from", "pl_to"):
            data[key] = [r[key] for r in rows]
        return self.client.post(reverse("settlement_sheet"), data, follow=True), data

    def done(self):
        return ServerOperation.objects.filter(action__in=("settle_cr", "settle_dr"), ok=True)

    # ---------------------------------------------------------------- the list under the picker

    def test_a_group_gives_its_accounts_and_an_account_by_number_gives_itself(self):
        got = self.client.get(reverse("settlement_accounts"), {"group": self.b}).json()
        self.assertEqual(got["error"], "")
        self.assertEqual({a["login"] for a in got["accounts"]}, {881102, 881107, 881109})
        self.assertTrue(all(a["group"] == self.b and a["name"] for a in got["accounts"]))
        one = self.client.get(reverse("settlement_accounts"), {"login": 881102}).json()
        self.assertEqual((one["error"], one["accounts"][0]["login"], one["accounts"][0]["balance"]), ("", 881102, 417.0))

    def test_an_unknown_group_or_account_gives_a_plain_message(self):
        self.assertEqual(self.client.get(reverse("settlement_accounts"), {"group": "real\\Nope"}).json()["error"], "Choose one of the groups in the list.")
        self.assertIn("no account 999999", self.client.get(reverse("settlement_accounts"), {"login": 999999}).json()["error"])

    def test_only_the_desk_login_can_use_the_list_and_the_sheet(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("settlement_accounts"), {"group": self.b}).status_code, 302)
        self.client.force_login(get_user_model().objects.get(username="boss"))
        self.assertEqual(self.client.get(reverse("settlement_accounts"), {"group": self.b}).status_code, 302)
        self.assertEqual(self.client.post(reverse("settlement_sheet"), {"nonce": "x", "login": ["881102"]}).status_code, 302)
        self.assertEqual(self.done().count(), 0)

    # ---------------------------------------------------------------- sending the sheet

    def test_the_page_has_the_sheet_and_a_new_number_each_time(self):
        first = self.client.get(self.url)
        self.assertContains(first, 'id="sheet-form"')
        self.assertContains(first, 'id="acct-list"')
        self.assertNotEqual(first.context["sheet_nonce"], self.client.get(self.url).context["sheet_nonce"])

    def test_rows_from_two_groups_are_done_together_each_with_its_own_record(self):
        page, _ = self.send([self.row(881102, "dr", "10", "20", "slip 1"), self.row(881101, "cr", "5", "0", "slip 2")])
        self.assertContains(page, "All 2 rows worked")
        ops = {o.login: o for o in self.done()}
        self.assertEqual((ops[881102].action, ops[881102].amount, ops[881102].a_pct), ("settle_dr", Decimal("10.00"), Decimal("20.00")))
        self.assertEqual((ops[881101].action, ops[881101].amount, ops[881101].a_pct), ("settle_cr", Decimal("5.00"), Decimal("0.00")))
        self.assertIn(f"Settlement DR by #{self.settler.pk} slip 1", ops[881102].reference)
        from mt5.manager_service import _FAKE_ACCOUNTS
        self.assertEqual((_FAKE_ACCOUNTS[881102]["balance"], _FAKE_ACCOUNTS[881101]["balance"]), (407.0, 1100.0))
        self.assertEqual(self.client.get(self.url).context["sheet_rows"], [])               # the rows that worked left the saved sheet

    def test_one_wrong_row_and_nothing_at_all_is_done(self):
        page, _ = self.send([self.row(881102, reference="slip 1"), self.row(881101, "cr", "5", "0", reference="")])
        self.assertContains(page, "Nothing was done. Row 2 (account 881101): Write the settlement reference.")
        self.assertEqual(self.done().count(), 0)
        self.assertEqual([r["login"] for r in page.context["sheet_rows"]], ["881102", "881101"])     # both rows are still on the saved sheet

    def test_a_row_that_mt5_refuses_does_not_stop_the_others_and_comes_back(self):
        page, _ = self.send([self.row(881109, "dr", "500", "10", "too much"), self.row(881102, "dr", "10", "20", "slip 1")])
        self.assertContains(page, "1 of 2 rows worked")
        self.assertEqual([o.login for o in self.done()], [881102])
        self.assertEqual([(r["login"], r["amount"]) for r in page.context["sheet_rows"]], [("881109", "500")])
        from mt5.manager_service import _FAKE_ACCOUNTS
        self.assertEqual(_FAKE_ACCOUNTS[881109]["balance"], 10.0)

    def test_sending_the_same_sheet_twice_never_repeats_the_money(self):
        rows = [self.row(881102)]
        _, data = self.send(rows)
        again = self.client.post(reverse("settlement_sheet"), data, follow=True)
        self.assertContains(again, "already sent")
        self.assertEqual(self.done().count(), 1)

    def test_an_empty_sheet_a_wrong_percent_and_too_many_rows_are_refused(self):
        self.assertContains(self.send([])[0], "The sheet is empty")
        self.assertContains(self.send([self.row(881102, a_pct="140")])[0], "A percentage is from 0 to 100")
        self.assertContains(self.send([self.row(881102, amount="0")])[0], "The amount must be more than 0")
        many = self.send([self.row(881102)] * 41)[0]
        self.assertContains(many, "At most 40 rows")
        self.assertEqual(self.done().count(), 0)

    def test_a_get_to_the_send_address_only_goes_back(self):
        self.assertRedirects(self.client.get(reverse("settlement_sheet")), self.url)

    def test_the_client_share_is_saved_with_each_row_and_must_fit_with_the_a_book_percent(self):
        page, _ = self.send([self.row(881102, "dr", "10", "20", "slip 1", c_pct="30"), self.row(881101, "cr", "5", "0", "slip 2")])
        self.assertContains(page, "All 2 rows worked")
        ops = {o.login: o for o in self.done()}
        self.assertEqual((ops[881102].c_pct, ops[881102].a_pct), (Decimal("30.00"), Decimal("20.00")))
        self.assertIsNone(ops[881101].c_pct)                                                       # left empty: not typed
        before = self.done().count()
        refused = self.send([self.row(881102, "dr", "10", "80", "slip 3", c_pct="30")])[0]
        self.assertContains(refused, "Client / partner % and A-book % together cannot be more than 100")
        self.assertEqual(self.done().count(), before)

    def test_the_page_asks_for_the_client_share_in_the_sheet_and_the_single_form(self):
        sheet = self.client.get(self.url)
        self.assertContains(sheet, "Client / partner %")
        self.assertContains(sheet, "fill-c")
        single = self.client.get(self.url, {"login": 881102})
        self.assertContains(single, 'name="c_pct"')

    # ---------------------------------------------------------------- the account's P/L for the dates

    def test_the_list_gives_each_accounts_closed_pl_for_the_dates(self):
        got = self.client.get(reverse("settlement_accounts"), {"group": self.b, "gfrom": DAY, "gto": DAY}).json()
        self.assertEqual((got["pl_from"], got["pl_to"], got["pl_error"]), (DAY, DAY, ""))
        self.assertEqual({a["login"]: a["pl"] for a in got["accounts"]}, {881102: -83.0, 881107: 59.0, 881109: 0.0})
        one = self.client.get(reverse("settlement_accounts"), {"login": 881102, "gfrom": DAY, "gto": DAY}).json()
        self.assertEqual((one["accounts"][0]["pl"], one["pl_from"]), (-83.0, DAY))

    def test_the_same_pl_as_the_all_mt5_accounts_page(self):
        got = {a["login"]: a["pl"] for a in self.client.get(reverse("settlement_accounts"), {"group": self.b, "gfrom": DAY, "gto": DAY}).json()["accounts"]}
        self.client.force_login(get_user_model().objects.get(username="boss"))
        page = self.client.get(reverse("staff_mt5_users"), {**self.params, "book": "b"})
        theirs = {r["login"]: r["period"]["pl"] for r in page.context["rows"] if r["login"] in got}
        self.assertEqual(got, {k: round(v, 2) for k, v in theirs.items()})

    def test_wrong_dates_give_no_pl_and_say_why(self):
        got = self.client.get(reverse("settlement_accounts"), {"group": self.b, "gfrom": "2026-12-10", "gto": "2026-12-01"}).json()
        self.assertEqual(got["pl_error"], "The first day is after the last day.")
        self.assertTrue(all(a["pl"] is None for a in got["accounts"]))

    def test_the_pl_comes_back_with_a_row_that_was_refused(self):
        page, _ = self.send([self.row(881102, "dr", "10", "20", "", pl="-83.0", pl_from=DAY, pl_to=DAY)])
        back = page.context["sheet_rows"][0]
        self.assertEqual((back["pl"], back["pl_from"], back["pl_to"]), ("-83.0", DAY, DAY))

    def test_the_sheet_has_the_pl_and_the_share_columns_and_totals(self):
        page = self.client.get(self.url)
        for text in ("P/L (dates above)", 'id="tot-pl"', 'id="tot-c"', 'id="tot-a"', 'id="tot-b"', 'id="tot-o"', "Client / partner", "B-book (we keep)", "Our sharing (A + B)",
                     'id="fill-c"', 'id="fill-a"', 'id="fill-b"', 'id="fill-o"'):
            self.assertContains(page, text)

    # ---------------------------------------------------------------- the picker says which groups have accounts

    def test_the_picker_counts_the_accounts_of_each_group_and_puts_the_empty_ones_last(self):
        from mt5.models import GroupMapping, MT5Group
        empty = MT5Group.objects.exclude(name__in=[self.a, self.b]).exclude(name__icontains="Mix").first()
        mapping, _ = GroupMapping.objects.get_or_create(group=empty)
        mapping.kind, mapping.book = "live", "B"
        mapping.save()
        page = self.client.get(self.url)
        counts = {g["name"]: g["accounts"] for g in page.context["group_choices"]}
        self.assertEqual((counts[self.b], counts[empty.name]), (3, 0))
        self.assertGreater(counts[self.a], 3)
        self.assertContains(page, "Groups with accounts")
        self.assertContains(page, "Groups with no accounts on MT5")
        self.assertContains(page, f"{self.b} (B-book, 3 accounts)")
        self.assertContains(page, f"{empty.name} (B-book, no accounts)")

    # ---------------------------------------------------------------- the balance and the closing balance

    def test_the_list_gives_the_balance_now_and_the_closing_balance_for_the_dates(self):
        got = self.client.get(reverse("settlement_accounts"), {"group": self.b, "gfrom": DAY, "gto": DAY}).json()
        by = {a["login"]: a for a in got["accounts"]}
        self.assertEqual((by[881102]["balance"], by[881102]["close"]), (417.0, 417.0))
        self.assertEqual((by[881109]["balance"], by[881109]["close"]), (10.0, 10.0))
        one = self.client.get(reverse("settlement_accounts"), {"login": 881107, "gfrom": DAY, "gto": DAY}).json()["accounts"][0]
        self.assertEqual((one["balance"], one["close"]), (309.0, 309.0))

    def test_wrong_dates_give_no_closing_balance_either(self):
        got = self.client.get(reverse("settlement_accounts"), {"group": self.b, "gfrom": "2026-12-10", "gto": "2026-12-01"}).json()
        self.assertTrue(all(a["close"] is None and a["pl"] is None for a in got["accounts"]))

    # ---------------------------------------------------------------- the sheet is kept on the server, by group

    def save(self, rows):
        import json
        return self.client.post(reverse("settlement_sheet_save"), json.dumps({"rows": rows}), content_type="application/json")

    def test_the_sheet_is_saved_on_the_server_and_comes_back_after_a_reload(self):
        rows = [self.row(881102, group=self.b, name="x", pl="-83.0", pl_from=DAY, pl_to=DAY), self.row(881101, "cr", "5", "0", "s2", group=self.a)]
        self.assertEqual(self.save(rows).json(), {"ok": True, "count": 2})
        back = self.client.get(self.url).context["sheet_rows"]
        self.assertEqual([(r["login"], r["group"], r["pl"]) for r in back], [("881102", self.b, "-83.0"), ("881101", self.a, "")])
        self.assertContains(self.client.get(self.url), 'id="sheet-rows"')

    def test_an_account_is_on_the_saved_sheet_once_and_the_sheet_has_a_limit(self):
        self.save([self.row(881102), self.row(881102, amount="99"), self.row(881101)] + [self.row(900000 + i) for i in range(60)])
        rows = self.client.get(self.url).context["sheet_rows"]
        self.assertEqual(len(rows), 40)
        self.assertEqual([r["amount"] for r in rows if r["login"] == "881102"], ["10"])

    def test_saving_needs_the_desk_login_and_a_post(self):
        self.assertEqual(self.client.get(reverse("settlement_sheet_save")).status_code, 405)
        self.assertEqual(self.client.post(reverse("settlement_sheet_save"), "not json", content_type="application/json").status_code, 400)
        self.client.logout()
        self.assertEqual(self.save([self.row(881102)]).status_code, 302)

    def test_sending_one_groups_rows_leaves_the_other_groups_on_the_saved_sheet(self):
        self.save([self.row(881102, group=self.b), self.row(881101, "cr", "5", "0", "s2", group=self.a)])
        page, _ = self.send([self.row(881102, group=self.b)])                                       # the group B tab only
        self.assertContains(page, "All 1 rows worked")
        self.assertEqual([r["login"] for r in page.context["sheet_rows"]], ["881101"])             # the A-book row is still there, not sent
        self.assertEqual([o.login for o in self.done()], [881102])

    def test_a_refused_row_stays_on_the_saved_sheet_with_what_was_typed(self):
        self.save([self.row(881109, "dr", "500", "10", "too much", group=self.b), self.row(881101, group=self.a)])
        page, _ = self.send([self.row(881109, "dr", "500", "10", "too much", group=self.b)])
        self.assertEqual([(r["login"], r["amount"]) for r in page.context["sheet_rows"]], [("881109", "500"), ("881101", "10")])

    def test_a_row_taken_off_the_sheet_just_before_sending_does_not_come_back(self):
        self.save([self.row(881102, group=self.b), self.row(881101, "cr", "5", "0", "s2", group=self.b)])      # both are saved
        page, _ = self.send([self.row(881102, group=self.b)], sheet_logins="881102")                          # 881101 was taken off, the page did not save it yet
        self.assertEqual(page.context["sheet_rows"], [])

    def test_the_page_has_the_group_tabs_the_overall_view_and_the_balance_columns(self):
        page = self.client.get(self.url)
        for text in ('id="sheet-tabs"', 'id="sheet-groups"', "Totals by group", "Balance now", "Closing balance", 'id="tot-bal"', 'id="tot-close"', "Clear this view", 'id="sheet-logins"'):
            self.assertContains(page, text)

    # ---------------------------------------------------------------- read only: settlement switched off

    def test_the_accounts_list_gives_our_sharing_from_the_group_split(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=Decimal("50"), a_pct=Decimal("10"), b_pct=Decimal("40"))
        got = self.client.get(reverse("settlement_accounts"), {"group": self.b, "gfrom": DAY, "gto": DAY}).json()
        self.assertEqual((got["our_pct"], got["split"]), ("50.00", {"c": "50.00", "a": "10.00", "b": "40.00"}))
        again = self.client.get(reverse("settlement_accounts"), {"group": self.b.upper(), "gfrom": DAY, "gto": DAY}).json()      # the letter case does not matter
        self.assertEqual(again["our_pct"], "50.00")

    def test_a_group_without_a_split_gives_no_sharing_to_fill_in(self):
        got = self.client.get(reverse("settlement_accounts"), {"group": self.a, "gfrom": DAY, "gto": DAY}).json()
        self.assertEqual((got["our_pct"], got["split"]), (None, None))

    @override_settings(SETTLEMENT_LIVE=False)
    def test_switched_off_the_page_is_a_read_only_group_sheet(self):
        page = self.client.get(self.url)
        for text in ('id="ro-sheet"', "Profit and loss", "Company sharing P&amp;L", "Company sharing in deposit", "Client / partner sharing in deposit", 'id="ro-pct"', "Read only for now"):
            self.assertContains(page, text)
        for text in ('id="sheet-form"', 'id="acct-list"', "Do the sheet"):
            self.assertNotContains(page, text)
        one = self.client.get(self.url, {"login": 881102})
        self.assertNotContains(one, "New settlement on")                                              # the account is shown, there is no form to settle it
        self.assertContains(one, "881102")

    @override_settings(SETTLEMENT_LIVE=False)
    def test_switched_off_no_money_moves_from_the_page_or_the_sheet(self):
        nonce = self.client.get(self.url).context["sheet_nonce"]
        page, _ = self.send([self.row(881102, group=self.b)], nonce=nonce)
        self.assertContains(page, "switched off")
        single = self.client.post(self.url, {"nonce": "x", "login": "881102", "way": "dr", "amount": "10", "a_pct": "20", "reference": "slip"}, follow=True)
        self.assertContains(single, "switched off")
        self.assertEqual(list(self.done()), [])

    def test_switched_on_the_entry_sheet_and_settle_form_are_there(self):
        self.assertContains(self.client.get(self.url), 'id="sheet-form"')
        self.assertContains(self.client.get(self.url, {"login": 881102}), "New settlement on")
        self.assertNotContains(self.client.get(self.url), 'id="ro-sheet"')
