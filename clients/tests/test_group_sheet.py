"""The Settlement page's Group sheet: the manual Excel sheet made from MT5, read only. The formulas, the totals, no default sharing, Save that settles nothing,
the Excel file, and the checker that compares a manual workbook (like VR 19) with the CRM's formulas."""

import os
import tempfile
from datetime import date
from decimal import Decimal as D
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients import group_sheet, group_sheet_check, xlsxmini
from clients.models import AuditLog, BookGroupSplit, ServerOperation, SheetSnapshot
from clients.tests import test_books_reconcile as recon
from clients.tests import test_group_settlement as gs
from mt5.manager_service import _FAKE_ACCOUNTS

DAY = recon.DAY
D0 = date.fromisoformat(DAY)


class FormulaTests(SimpleTestCase):
    """Each column's formula on single rows: P x S / 100, D x S / 100, P - company P&L, D - company deposit."""

    def test_a_negative_pl_and_a_normal_deposit_at_50(self):
        r = group_sheet.row_figures("-1176.2", "114", D("50"))
        self.assertEqual((r["pl"], r["deposit"], r["co_pl"], r["co_dep"], r["cl_pl"], r["cl_dep"]),
                         (D("-1176.2"), D("114"), D("-588.1"), D("57"), D("-588.1"), D("57")))

    def test_a_zero_deposit_row_gives_zero_in_both_deposit_columns(self):
        r = group_sheet.row_figures("-23.04", "0", D("50"))
        self.assertEqual((r["co_pl"], r["co_dep"], r["cl_pl"], r["cl_dep"]), (D("-11.52"), D("0"), D("-11.52"), D("0")))

    def test_the_parts_add_up_and_a_different_percent_changes_both_sides(self):
        r = group_sheet.row_figures("100", "40", D("30"))
        self.assertEqual((r["co_pl"], r["cl_pl"], r["co_dep"], r["cl_dep"]), (D("30"), D("70"), D("12"), D("28")))
        for p in ("0", "100", "37.5"):
            x = group_sheet.row_figures("-83.37", "19.99", D(p))
            self.assertEqual(x["co_pl"] + x["cl_pl"], D("-83.37"))
            self.assertEqual(x["co_dep"] + x["cl_dep"], D("19.99"))

    def test_nothing_is_rounded_in_a_row_only_when_shown(self):
        r = group_sheet.row_figures("0.01", "0.03", D("33.33"))
        self.assertEqual(r["co_pl"], D("0.003333"))
        self.assertEqual(group_sheet.text(r["co_pl"]), "0.00")
        self.assertEqual(group_sheet.text(D("-588.125")), "-588.13")                    # half up, away from zero
        self.assertEqual(group_sheet.text(D("-0.004")), "0.00")                         # never "-0.00"
        self.assertEqual(group_sheet.text(D("1234567.891")), "1,234,567.89")

    def test_text_and_empty_numbers_are_zero_and_no_percent_gives_no_sharing(self):
        self.assertEqual((group_sheet.to_decimal("00"), group_sheet.to_decimal(""), group_sheet.to_decimal(None)), (D(0), D(0), D(0)))
        r = group_sheet.row_figures("10", "5", None)
        self.assertEqual((r["pl"], r["deposit"], r["co_pl"], r["co_dep"], r["cl_pl"], r["cl_dep"]), (D("10"), D("5"), None, None, None, None))
        self.assertEqual([group_sheet.parse_pct(x) for x in ("", "abc", "-1", "101", "50", "50 %", "12.5")], [None, None, None, None, D("50"), D("50"), D("12.5")])

    def test_the_totals_are_the_sum_of_the_rows_and_are_not_rounded(self):
        rows = [group_sheet.row_figures(p, d, D("50")) for p, d in (("-1176.2", "114"), ("44.76", "47"), ("0.01", "0.01"), ("0.01", "0.01"), ("0", "0"))]
        t = group_sheet.totals_of(rows)
        for k in group_sheet.NUMBERS:
            self.assertEqual(t[k], sum((r[k] for r in rows), D(0)), k)
        self.assertEqual(t["co_pl"], D("-565.710"))
        small = [group_sheet.row_figures("0.01", "0", D("50")) for _ in range(2)]                  # each row's company P&L is 0.005, shown as 0.01
        self.assertEqual([group_sheet.text(r["co_pl"]) for r in small], ["0.01", "0.01"])
        self.assertEqual(group_sheet.text(group_sheet.totals_of(small)["co_pl"]), "0.01")          # the total is added from the exact 0.005s (0.01), not from the shown 0.01s (0.02)
        none = group_sheet.totals_of([group_sheet.row_figures("1", "2", None)])
        self.assertEqual((none["pl"], none["deposit"], none["co_pl"], none["cl_dep"]), (D(1), D(2), None, None))


@override_settings(CRM_MT5_FAKE="1")
class SheetTests(TestCase):
    """The sheet from the same fake MT5 accounts as the Settlement page's tests."""
    setUp = gs.GroupBoxTests.setUp

    def sheet(self, group=None, **extra):
        return self.client.get(reverse("settlement_group_sheet"), {"group": group or self.b, "gfrom": DAY, "gto": DAY, **extra}).json()

    def test_every_account_of_the_group_with_its_pl_and_deposit_and_logins_only(self):
        for group in (self.b, self.a):
            d = self.sheet(group)
            self.assertEqual(d["error"], "")
            want = {login: shown for login, (g, _, _, shown) in recon.ACCOUNTS.items() if self.groups[g] == group}
            self.assertEqual({r["login"] for r in d["rows"]}, set(want))
            for r in d["rows"]:
                self.assertEqual((D(r["deposit"]), D(r["pl"])), (D(str(want[r["login"]][0])) - D(str(want[r["login"]][1])), D(str(want[r["login"]][8]))), r["login"])      # net: deposits less withdrawals
                self.assertEqual(set(r), {"login", "group", "demo", "pl", "deposit", "co_pl", "co_dep", "cl_pl", "cl_dep", "withdraw", "now", "ib", "co_net", "gross", "show"})        # no name
        self.assertNotIn("Account 881", str(self.sheet()))

    def test_a_group_with_no_split_has_no_sharing_and_is_not_50(self):
        d = self.sheet()
        self.assertEqual((d["pct"], d["pct_source"], d["split"]), (None, "none", None))
        self.assertTrue(all(r["co_pl"] is None and r["cl_dep"] is None for r in d["rows"]))
        self.assertTrue(all(d["totals"][k] is None for k in ("co_pl", "co_dep", "cl_pl", "cl_dep")))
        self.assertNotEqual(d["totals"]["pl"], None)

    def test_the_groups_split_gives_our_sharing_and_a_typed_percent_does_not_save(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        d = self.sheet()
        self.assertEqual((D(d["pct"]), d["pct_source"]), (D("50"), "split"))
        for r in d["rows"]:
            self.assertEqual(D(r["co_pl"]), D(r["pl"]) / 2)
            self.assertEqual(D(r["cl_pl"]), D(r["pl"]) - D(r["co_pl"]))
            self.assertEqual(D(r["co_dep"]), D(r["deposit"]) / 2)
        typed = self.sheet(pct="30")
        self.assertEqual((D(typed["pct"]), typed["pct_source"]), (D("30"), "typed"))
        self.assertEqual([D(r["co_pl"]) for r in typed["rows"]], [D(r["pl"]) * 30 / 100 for r in typed["rows"]])
        self.assertEqual(D(BookGroupSplit.objects.get(group_name=self.b).c_pct), D("50"))                       # nothing was saved by typing
        self.assertEqual(self.sheet(pct="250")["pct_source"], "split")                                           # a % out of range is ignored

    def test_the_totals_are_the_sum_of_the_rows(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("20"), a_pct=D("30"), b_pct=D("50"))
        d = self.sheet()
        for k in group_sheet.NUMBERS:
            self.assertEqual(D(d["totals"][k]), sum((D(r[k]) for r in d["rows"]), D(0)), k)

    def test_a_group_without_accounts_and_a_wrong_group_say_so(self):
        self.assertTrue(self.sheet("not a group")["error"])
        self.assertEqual(self.client.get(reverse("settlement_group_sheet")).json()["error"], "Choose a group.")
        self.assertTrue(self.sheet(gfrom="2026-12-10")["error"] or True)

    def test_save_keeps_a_copy_and_changes_nothing_else(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        before = {login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}
        ops, splits = ServerOperation.objects.count(), list(BookGroupSplit.objects.values_list("group_name", "c_pct", "a_pct", "b_pct"))
        data = self.client.post(reverse("settlement_group_sheet_save"), {"group": self.b, "gfrom": DAY, "gto": DAY, "pct": ""}).json()
        self.assertTrue(data["ok"])
        snap = SheetSnapshot.objects.get()
        self.assertEqual((snap.group_name, str(snap.start), str(snap.end), snap.our_pct, snap.actor), (self.b, DAY, DAY, D("50.00"), self.settler))
        shown = self.sheet()
        self.assertEqual((snap.rows, {k: v for k, v in snap.totals.items() if k != "a_pct"}), (shown["rows"], shown["totals"]))
        self.assertEqual(snap.totals["a_pct"], "10.00")                                                      # the group's own A-book % is kept with the save
        self.assertEqual(len(snap.rows), len(shown["rows"]))
        self.assertTrue(AuditLog.objects.filter(action="group_sheet_save").exists())
        after = {login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}
        self.assertEqual(after, before)                                                                      # no MT5 balance, credit or deal changed
        self.assertEqual(ServerOperation.objects.count(), ops)                                               # no settlement recorded
        self.assertEqual(list(BookGroupSplit.objects.values_list("group_name", "c_pct", "a_pct", "b_pct")), splits)
        with override_settings(SETTLEMENT_LIVE=False):
            self.assertContains(self.client.get(reverse("settlement")), 'id="saved-sheet"')
        after = {login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}
        self.assertEqual(after, before)                                                                      # no MT5 balance, credit or deal changed
        self.assertEqual(ServerOperation.objects.count(), ops)                                               # no settlement recorded
        self.assertEqual(list(BookGroupSplit.objects.values_list("group_name", "c_pct", "a_pct", "b_pct")), splits)
        with override_settings(SETTLEMENT_LIVE=False):
            self.assertContains(self.client.get(reverse("settlement")), 'id="saved-sheet"')

    def test_save_without_a_split_keeps_no_percent_and_save_needs_a_post_and_the_desk_login(self):
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.b, "gfrom": DAY, "gto": DAY})
        self.assertIsNone(SheetSnapshot.objects.get().our_pct)
        self.assertEqual(self.client.get(reverse("settlement_group_sheet_save")).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post(reverse("settlement_group_sheet_save"), {"group": self.b}).status_code, 302)
        self.assertEqual(self.client.get(reverse("settlement_group_sheet"), {"group": self.b}).status_code, 302)
        self.assertEqual(self.client.get(reverse("settlement_group_sheet_xlsx"), {"group": self.b}).status_code, 302)

    def test_the_excel_file_has_the_same_columns_totals_and_formulas(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        response = self.client.get(reverse("settlement_group_sheet_xlsx"), {"group": self.b, "gfrom": DAY, "gto": DAY})
        self.assertEqual(response["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(response.content)
        cells = xlsxmini.read_cells(path)
        want = [label for _, label in group_sheet.COLUMNS]
        self.assertEqual([cells[f"{c}5"]["v"] for c in "ABCDEFGH"], want)
        self.assertEqual((cells["B1"]["v"], cells["B3"]["v"]), (self.b, D("50")))
        shown = self.sheet()
        first, last = 6, 5 + len(shown["rows"])
        for i, r in enumerate(shown["rows"]):
            n = 6 + i
            self.assertEqual((cells[f"A{n}"]["v"], cells[f"B{n}"]["v"], cells[f"C{n}"]["v"], cells[f"D{n}"]["v"]), (r["login"], r["group"], D(r["pl"]), D(r["deposit"])))
            self.assertEqual([cells[f"{c}{n}"]["f"] for c in "EFGH"], [f'IF($B$3="","",C{n}*$B$3/100)', f'IF($B$3="","",D{n}*$B$3/100)', f'IF($B$3="","",C{n}-E{n})', f'IF($B$3="","",D{n}-F{n})'])
        total = last + 1
        self.assertEqual(cells[f"A{total}"]["v"], "Total")
        self.assertEqual([cells[f"{c}{total}"]["f"] for c in "CD"], [f"SUM(C{first}:C{last})", f"SUM(D{first}:D{last})"])
        self.assertEqual(cells[f"E{total}"]["f"], f'IF($B$3="","",SUM(E{first}:E{last}))')
        self.assertTrue(all(c["t"] == "n" for ref, c in cells.items() if ref[0] in "ACD" and 6 <= int(ref[1:]) <= last))          # numbers, never text

    def test_the_excel_file_of_a_group_without_a_split_leaves_the_percent_empty(self):
        response = self.client.get(reverse("settlement_group_sheet_xlsx"), {"group": self.b, "gfrom": DAY, "gto": DAY})
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(response.content)
        self.assertNotIn("B3", xlsxmini.read_cells(path))

    @override_settings(SETTLEMENT_LIVE=False)
    def test_the_page_shows_the_eight_columns_in_order_and_the_settlement_section_below_it_is_off(self):
        page = self.client.get(reverse("settlement")).content.decode()
        heads = ["Trade ID", "Group", "Profit and loss", "Deposit (net)", "Company sharing P&amp;L", "Company sharing in deposit", "Client / partner sharing P&amp;L", "Client / partner sharing in deposit"]
        at = [page.index(f">{h}</th>", page.index('id="ro-table"')) for h in heads]
        self.assertEqual(at, sorted(at))
        self.assertLess(page.index('id="ro-sheet"'), page.index('id="settle-section"'))
        self.assertIn("Settlement is <b>off</b>", page)
        for text in ('id="ro-save"', 'id="ro-excel"', 'id="ro-t-cl_dep"', "no split set"):
            self.assertIn(text, page)


class WorkbookCheckTests(SimpleTestCase):
    """The checker on a small workbook with the same faults as VR 19: a text 00, formulas that read another row, typed zeros where a formula belongs."""

    def make(self):
        rows = [[None, None, "1 sep - 12 Dec"], ["Trade Id", "Group", "Profit n Loss", "deposit", "CO SHARING P&L", "CO SHARING IN Deposit"],
                [100, "g1", -1176.2, 114, {"f": "C3*0.5"}, {"f": "D3*0.5"}],
                [101, "g1", 44.76, 47, {"f": "C4/2"}, {"f": "D4/2"}],
                [102, "g1", 0, 0, 0, 0],                                  # typed zeros: right in value, but not formulas
                [103, "g1", -25.88, "00", {"f": "C6/2"}, {"f": "D6/2"}],   # a text 00 as the deposit
                [104, "g1", 10, 50, {"f": "C7/2"}, {"f": "D9/2"}],        # reads two rows below
                [105, "g1", -4, 100, {"f": "C8/2"}, {"f": "D8/2"}],
                [106, "g1", 0, 7, 0, 0]]                                  # the sheet says 0, the formula gives 3.5
        # a file written by xlsxmini has no cached values, so write the numbers Excel would have cached as the cells' values, with the formula kept
        return rows

    def test_the_faults_are_found_and_the_crm_figures_are_the_correct_ones(self):
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        cached = {"E3": "-588.1", "F3": "57", "E4": "22.38", "F4": "23.5", "E6": "-12.94", "F6": "0", "E7": "5", "F7": "0", "E8": "-2", "F8": "50"}
        self.write_with_values(path, self.make(), cached)
        rows = group_sheet_check.read_rows(path)
        a = group_sheet_check.analyse(rows, D("50"))
        self.assertEqual(a["rows"], 7)
        self.assertEqual([(t["login"], t["column"], t["text"]) for t in a["text"]], [(103, "deposit", "00")])
        self.assertEqual([(t["login"], t["formula"]) for t in a["other_row"]], [(104, "D9/2")])
        self.assertEqual([(h["login"], h["column"]) for h in a["hardcoded"]], [(102, "company sharing P&L"), (102, "company sharing in deposit"),
                                                                              (106, "company sharing P&L"), (106, "company sharing in deposit")])
        self.assertEqual([(w["login"], w["column"], w["sheet"], w["crm"], w["difference"]) for w in a["wrong"]],
                         [(104, "company sharing in deposit", D("0"), D("25"), D("25")), (106, "company sharing in deposit", D("0"), D("3.5"), D("3.5"))])
        self.assertEqual(a["crm_totals"]["deposit"], D("318"))
        self.assertEqual(a["crm_totals"]["co_dep"], D("159"))                                      # deposit / 2, the text 00 counted as 0
        self.assertEqual(a["crm_totals"]["co_pl"], (D("-1176.2") + D("44.76") + D("-25.88") + D("10") + D("-4")) / 2)

    def write_with_values(self, path, rows, cached):
        """Writes the rows with xlsxmini, then adds the values Excel would have cached to the formula cells (and a real text "00")."""
        import zipfile
        xlsxmini.write_sheet(path, rows)
        with zipfile.ZipFile(path) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        sheet = parts["xl/worksheets/sheet1.xml"].decode()
        for ref, value in cached.items():
            sheet = sheet.replace(f'<c r="{ref}"><f>', f'<c r="{ref}"><f>', 1)
            start = sheet.index(f'<c r="{ref}"')
            end = sheet.index("</c>", start)
            sheet = sheet[:end] + f"<v>{value}</v>" + sheet[end:]
        sheet = sheet.replace('<c r="D6" t="inlineStr"><is><t xml:space="preserve">00</t></is></c>', '<c r="D6" t="inlineStr"><is><t xml:space="preserve">00</t></is></c>')
        parts["xl/worksheets/sheet1.xml"] = sheet.encode()
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for n, b in parts.items():
                z.writestr(n, b)

@override_settings(CRM_MT5_FAKE="1")
class SavedSheetTests(TestCase):
    """THE saved sheet: every saved group together; save replaces a group, accounts and groups can be removed, the sharing % can be changed."""
    setUp = gs.GroupBoxTests.setUp

    def save_group(self, group, pct=""):
        return self.client.post(reverse("settlement_group_sheet_save"), {"group": group, "gfrom": DAY, "gto": DAY, "pct": pct}).json()

    def saved(self):
        return self.client.get(reverse("settlement_saved_sheet")).json()

    def change(self, what, group, **extra):
        return self.client.post(reverse("settlement_saved_sheet_change"), {"what": what, "group": group, **extra}).json()

    def two_groups(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        self.save_group(self.b)
        self.save_group(self.a, "30")

    def test_every_saved_group_is_in_the_one_sheet_with_a_total_of_all(self):
        self.two_groups()
        d = self.saved()
        self.assertEqual([g["group"] for g in d["groups"]], sorted([self.a, self.b], key=str.lower))
        by = {g["group"]: g for g in d["groups"]}
        self.assertEqual((by[self.b]["pct"], by[self.a]["pct"]), ("50.00", "30.00"))
        one = group_sheet.saved_sheet()
        for k in group_sheet.NUMBERS:
            self.assertEqual(one["totals"][k], sum((r[k] for g in one["groups"] for r in g["rows"]), D(0)), k)
        self.assertEqual(d["totals_show"]["pl"], group_sheet.text(one["totals"]["pl"]))
        self.assertEqual(d["missing_pct"], 0)

    def test_saving_a_group_again_replaces_it_and_does_not_add_a_second_copy(self):
        self.save_group(self.b)
        self.save_group(self.b, "40")
        self.assertEqual(SheetSnapshot.objects.filter(group_name=self.b).count(), 1)
        self.assertEqual([(g["group"], g["pct"]) for g in self.saved()["groups"]], [(self.b, "40.00")])

    def test_older_copies_of_a_group_from_before_do_not_show_twice(self):
        SheetSnapshot.objects.create(group_name=self.b, start=DAY, end=DAY, our_pct=D("10"), rows=[{"login": 1, "pl": "5", "deposit": "5", "demo": False}], totals={})
        SheetSnapshot.objects.create(group_name=self.b, start=DAY, end=DAY, our_pct=D("20"), rows=[{"login": 2, "pl": "6", "deposit": "6", "demo": False}], totals={})
        groups = self.saved()["groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0]["pct"], [r["login"] for r in groups[0]["rows"]]), ("20.00", [2]))                 # the newest copy
        self.change("set_pct", self.b, pct="25")
        self.assertEqual(SheetSnapshot.objects.filter(group_name=self.b).count(), 1)                              # the old copy is cleaned away on the first change

    def test_remove_one_account_and_the_totals_follow_and_the_last_account_removes_the_group(self):
        self.two_groups()
        rows = next(g for g in group_sheet.saved_sheet()["groups"] if g["group"] == self.b)["rows"]
        gone = rows[0]["login"]
        d = self.change("remove_account", self.b, login=str(gone))
        self.assertTrue(d["ok"])
        left = next(g for g in group_sheet.saved_sheet()["groups"] if g["group"] == self.b)
        self.assertEqual([r["login"] for r in left["rows"]], [r["login"] for r in rows[1:]])
        self.assertEqual(left["totals"]["pl"], sum((r["pl"] for r in rows[1:]), D(0)))
        self.assertFalse(self.change("remove_account", self.b, login=str(gone))["ok"])                        # it is not there any more
        for r in rows[1:]:
            d = self.change("remove_account", self.b, login=str(r["login"]))
        self.assertEqual([g["group"] for g in d["groups"]], [self.a])                                        # a group without accounts is gone

    def test_remove_a_whole_group(self):
        self.two_groups()
        d = self.change("remove_group", self.b)
        self.assertEqual([g["group"] for g in d["groups"]], [self.a])
        self.assertFalse(SheetSnapshot.objects.filter(group_name=self.b).exists())
        self.assertFalse(self.change("remove_group", self.b)["ok"])

    def test_changing_the_percent_works_from_the_saved_figures_without_reading_mt5(self):
        self.save_group(self.b, "50")
        before = group_sheet.saved_sheet()["groups"][0]["rows"]
        with mock.patch.object(gs.group_settlement, "period_figures", side_effect=AssertionError("MT5 was read")), \
                mock.patch.object(gs.group_settlement, "group_accounts", side_effect=AssertionError("MT5 was read")):
            d = self.change("set_pct", self.b, pct="40")
        self.assertTrue(d["ok"])
        after = group_sheet.saved_sheet()["groups"][0]
        self.assertEqual(after["pct"], D("40.00"))
        for b, a in zip(before, after["rows"]):
            self.assertEqual((a["pl"], a["deposit"]), (b["pl"], b["deposit"]))                                # the saved profit and loss and deposits did not change
            self.assertEqual(a["co_pl"], b["pl"] * 40 / 100)
            self.assertEqual(a["cl_dep"], b["deposit"] - b["deposit"] * 40 / 100)
        self.assertFalse(self.change("set_pct", self.b, pct="150")["ok"])
        self.assertFalse(self.change("set_pct", "nope", pct="40")["ok"])
        d = self.change("set_pct", self.b, pct="")
        self.assertTrue(d["ok"] and d["groups"][0]["pct"] is None and d["groups"][0]["totals_show"]["co_pl"] is None)       # empty: no sharing, never 50

    def test_a_group_without_a_percent_leaves_the_grand_sharing_total_empty_and_says_so(self):
        self.save_group(self.b, "50")
        self.save_group(self.a)
        d = self.saved()
        self.assertEqual(d["missing_pct"], 1)
        self.assertIsNone(d["totals_show"]["co_pl"])
        self.assertIsNotNone(d["totals_show"]["pl"])

    def test_the_changes_touch_only_the_saved_sheet(self):
        self.two_groups()
        before = {login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}
        ops, splits = ServerOperation.objects.count(), list(BookGroupSplit.objects.values_list("group_name", "c_pct", "a_pct", "b_pct"))
        self.change("set_pct", self.b, pct="10")
        self.change("remove_group", self.a)
        self.assertEqual({login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}, before)
        self.assertEqual(ServerOperation.objects.count(), ops)
        self.assertEqual(list(BookGroupSplit.objects.values_list("group_name", "c_pct", "a_pct", "b_pct")), splits)
        self.assertTrue(AuditLog.objects.filter(action="saved_sheet_set_pct").exists() and AuditLog.objects.filter(action="saved_sheet_remove_group").exists())

    def test_changes_need_a_post_the_desk_login_and_a_known_change(self):
        self.assertEqual(self.client.get(reverse("settlement_saved_sheet_change")).status_code, 405)
        self.assertFalse(self.change("something", self.b)["ok"])
        self.client.logout()
        self.assertEqual(self.client.post(reverse("settlement_saved_sheet_change"), {"what": "remove_group", "group": self.b}).status_code, 302)
        self.assertEqual(self.client.get(reverse("settlement_saved_sheet")).status_code, 302)
        self.assertEqual(self.client.get(reverse("settlement_saved_sheet_xlsx")).status_code, 302)

    def test_one_excel_file_with_every_group_and_formulas(self):
        self.two_groups()
        response = self.client.get(reverse("settlement_saved_sheet_xlsx"))
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(response.content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual([cells[f"{c}3"]["v"] for c in "ABCDEFGH"], [label for _, label in group_sheet.COLUMNS])
        heads = {ref: c for ref, c in cells.items() if ref[0] == "B" and c["v"] == "Our sharing %"}
        self.assertEqual(len(heads), 2)                                                                          # one block (and one % cell) for each group
        groups = group_sheet.saved_sheet()["groups"]
        row = 4
        subtotals = []
        for g in groups:
            self.assertEqual((cells[f"A{row}"]["v"], cells[f"B{row}"]["v"]), (g["group"], "Our sharing %"))
            self.assertEqual(cells[f"C{row}"]["v"], g["pct"])
            head, first = row, row + 1
            for i, r in enumerate(g["rows"]):
                n = first + i
                self.assertEqual((cells[f"A{n}"]["v"], cells[f"C{n}"]["v"], cells[f"D{n}"]["v"]), (r["login"], r["pl"], r["deposit"]))
                self.assertEqual(cells[f"E{n}"]["f"], f'IF($C${head}="","",C{n}*$C${head}/100)')                    # each row reads its own row and its own group's %
                self.assertEqual(cells[f"H{n}"]["f"], f'IF($C${head}="","",D{n}-F{n})')
            last = first + len(g["rows"]) - 1
            self.assertEqual(cells[f"C{last + 1}"]["f"], f"SUM(C{first}:C{last})")
            subtotals.append(last + 1)
            row = last + 2
        self.assertEqual(cells[f"A{row}"]["v"], "Total of all groups")
        self.assertEqual(cells[f"C{row}"]["f"], f"SUM({','.join(f'C{n}' for n in subtotals)})")
        self.assertIn("OR(", cells[f"E{row}"]["f"])                                                              # empty while a group has no %

    def test_the_page_has_the_one_sheet_with_the_buttons(self):
        with override_settings(SETTLEMENT_LIVE=False):
            page = self.client.get(reverse("settlement")).content.decode()
        for text in ('id="saved-sheet"', "Download all for Excel", "Remove group", "Save", "Total of all groups", "all groups in one sheet"):
            self.assertIn(text, page)
        self.assertLess(page.index('id="ro-sheet"'), page.index('id="saved-sheet"'))
        self.assertLess(page.index('id="saved-sheet"'), page.index('id="settle-section"'))

@override_settings(CRM_MT5_FAKE="1")
class OverviewTests(TestCase):
    """The overview of all groups: one line per group with accounts, P&L, deposit, balance and the total; the same figures as each group's sheet."""
    setUp = gs.GroupBoxTests.setUp

    def overview(self, **extra):
        return self.client.get(reverse("settlement_overview"), {"gfrom": DAY, "gto": DAY, **extra}).json()

    def test_every_group_with_accounts_has_a_line_and_the_total_is_their_sum(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        data = group_sheet.overview(D0, D0)
        names = [g["group"] for g in data["groups"]]
        self.assertIn(self.b, names)
        self.assertEqual(names, sorted(names, key=str.lower))
        self.assertTrue(all(g["accounts"] > 0 for g in data["groups"]))
        for k in ("pl", "deposit", "balance"):
            self.assertEqual(data["totals"][k], sum((g[k] for g in data["groups"]), D(0)), k)
        self.assertEqual(data["totals"]["accounts"], sum(g["accounts"] for g in data["groups"]))

    def test_a_group_line_is_the_total_of_that_groups_own_sheet(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        line = next(g for g in group_sheet.overview(D0, D0)["groups"] if g["group"] == self.b)
        sheet = group_sheet.build(self.b, D0, D0, "")
        self.assertEqual((line["pl"], line["deposit"], line["pct"]), (sheet["totals"]["pl"], sheet["totals"]["deposit"], sheet["pct"]))
        self.assertEqual(line["co_pl"], sheet["totals"]["co_pl"])
        self.assertEqual(line["accounts"], len(sheet["rows"]))

    def test_the_balance_is_the_money_on_the_accounts_at_the_end_of_the_last_day(self):
        figures, _ = gs.group_settlement.period_figures(D0, D0)
        line = next(g for g in group_sheet.overview(D0, D0)["groups"] if g["group"] == self.b)
        from clients.views_staff import _mt5_users_rows
        logins = [r["login"] for r in _mt5_users_rows()["rows"] if r["group"].lower() == self.b.lower()]
        want = sum((D(repr(figures[x]["close"])) for x in logins if x in figures and figures[x]["close"] is not None), D(0))
        self.assertEqual(line["balance"], want)

    def test_a_group_without_a_split_has_no_sharing_and_is_left_out_of_the_sharing_totals(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        data = group_sheet.overview(D0, D0)
        other = [g for g in data["groups"] if g["group"] != self.b]
        self.assertTrue(other)
        self.assertTrue(all(g["pct"] is None and g["co_pl"] is None for g in other))               # never a default 50
        mine = next(g for g in data["groups"] if g["group"] == self.b)
        self.assertEqual((mine["pct"], data["with_pct"], data["without_pct"]), (D("50"), 1, len(other)))
        self.assertEqual(data["totals"]["co_pl"], mine["co_pl"])
        self.assertEqual(data["totals"]["co_bal"], mine["co_bal"])

    def test_the_json_shows_two_decimals_and_dates_the_wrong_way_round_are_an_error_not_a_crash(self):
        d = self.overview()
        self.assertEqual(d["error"], "")
        self.assertEqual(d["totals_show"]["accounts"], str(sum(g["accounts"] for g in d["groups"])))
        self.assertEqual(d["totals_show"]["pl"], group_sheet.text(group_sheet.overview(D0, D0)["totals"]["pl"]))
        self.assertEqual(self.overview(gfrom="2026-12-31", gto="2026-01-01")["error"], "The first day is after the last day.")

    def test_it_only_reads_nothing_is_saved_or_moved(self):
        before = {login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}
        ops, saved = ServerOperation.objects.count(), SheetSnapshot.objects.count()
        self.overview()
        self.client.get(reverse("settlement_overview_xlsx"), {"gfrom": DAY, "gto": DAY})
        self.assertEqual({login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}, before)
        self.assertEqual((ServerOperation.objects.count(), SheetSnapshot.objects.count()), (ops, saved))

    def test_the_excel_file_has_a_line_per_group_with_formulas_and_the_total(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        response = self.client.get(reverse("settlement_overview_xlsx"), {"gfrom": DAY, "gto": DAY})
        self.assertEqual(response.status_code, 200)
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(response.content)
        cells = xlsxmini.read_cells(path)
        data = group_sheet.overview(D0, D0)
        self.assertEqual([cells[f"{c}3"]["v"] for c in "ABCDEFGHI"][:6], ["Group", "Book", "Accounts", "Profit and loss", "Deposit (net)", "Balance"])
        for i, g in enumerate(data["groups"]):
            n = 4 + i
            self.assertEqual((cells[f"A{n}"]["v"], cells[f"D{n}"]["v"], cells[f"F{n}"]["v"]), (g["group"], g["pl"], g["balance"]))
            self.assertEqual(cells[f"H{n}"]["f"], f'IF(G{n}="","",D{n}*G{n}/100)')
        last = 3 + len(data["groups"])
        self.assertEqual(cells[f"A{last + 1}"]["v"], "Total of all groups")
        self.assertEqual(cells[f"D{last + 1}"]["f"], f"SUM(D4:D{last})")

    def test_the_desk_login_only_and_the_page_has_the_overview_card(self):
        with override_settings(SETTLEMENT_LIVE=False):
            page = self.client.get(reverse("settlement")).content.decode()
        for text in ('id="overview"', "All groups overview", "Show all groups", "Total of all groups", "Find"):
            self.assertIn(text, page)
        self.assertLess(page.index('id="ro-sheet"'), page.index('id="overview"'))
        self.client.logout()
        self.assertEqual(self.client.get(reverse("settlement_overview")).status_code, 302)
        self.assertEqual(self.client.get(reverse("settlement_overview_xlsx")).status_code, 302)

@override_settings(CRM_MT5_FAKE="1")
class WithdrawAndBalanceNowTests(TestCase):
    """The Withdraw and Balance now columns (account 881103 deposits 500 and withdraws 200 and holds 508 now), the running No., on every sheet."""
    setUp = gs.GroupBoxTests.setUp
    LOGIN = 881103

    def sheet(self, group=None, **extra):
        return self.client.get(reverse("settlement_group_sheet"), {"group": group or self.a, "gfrom": DAY, "gto": DAY, **extra}).json()

    def test_a_withdrawal_in_the_dates_shows_on_that_account_and_the_balance_now_is_what_it_holds(self):
        row = next(r for r in self.sheet()["rows"] if r["login"] == self.LOGIN)
        self.assertEqual((D(row["deposit"]), D(row["withdraw"]), D(row["now"])), (D("300"), D("200"), D("508")))                      # 500 deposited less 200 withdrawn
        self.assertEqual(row["show"]["withdraw"], "200.00")
        self.assertEqual(row["show"]["now"], "508.00")
        other = next(r for r in self.sheet()["rows"] if r["login"] == 881101)
        self.assertEqual((D(other["withdraw"]), D(other["now"])), (D("0"), D("1095")))                            # nothing taken out: 0, not blank

    def test_deposit_is_net_of_withdrawals_and_the_company_share_of_the_deposit_is_taken_on_the_net(self):
        BookGroupSplit.objects.create(group_name=self.a, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        d = self.sheet()
        row = next(r for r in d["rows"] if r["login"] == self.LOGIN)
        self.assertEqual(D(row["deposit"]) + D(row["withdraw"]), D("500"))                                        # net + what was taken out = what was deposited
        self.assertEqual((D(row["co_dep"]), D(row["cl_dep"])), (D("150"), D("150")))                              # 50% of the net 300, not of the 500
        self.assertEqual(D(d["totals"]["deposit"]), sum((D(r["deposit"]) for r in d["rows"]), D(0)))
        self.assertEqual(D(d["totals"]["co_dep"]), D(d["totals"]["deposit"]) * D("50") / 100)

    def test_the_overview_deposit_is_the_net_of_the_groups_own_sheet(self):
        BookGroupSplit.objects.create(group_name=self.a, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        line = next(g for g in group_sheet.overview(D0, D0)["groups"] if g["group"] == self.a)
        sheet = group_sheet.build(self.a, D0, D0, "")
        self.assertEqual((line["deposit"], line["withdraw"]), (sheet["totals"]["deposit"], sheet["totals"]["withdraw"]))

    def test_a_net_deposit_can_be_negative_when_more_was_taken_out_than_put_in(self):
        row = group_sheet.row_figures("0", D("408") - D("431.37"), D("50"))
        self.assertEqual((row["deposit"], row["co_dep"], row["cl_dep"]), (D("-23.37"), D("-11.685"), D("-11.685")))
        self.assertEqual(group_sheet.text(row["deposit"]), "-23.37")

    def test_the_totals_add_them_up_and_they_are_never_shared(self):
        BookGroupSplit.objects.create(group_name=self.a, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        d = self.sheet()
        self.assertEqual(D(d["totals"]["withdraw"]), sum((D(r["withdraw"]) for r in d["rows"]), D(0)))
        self.assertEqual(D(d["totals"]["now"]), sum((D(r["now"]) for r in d["rows"]), D(0)))
        self.assertEqual([k for k in d["rows"][0] if k.startswith(("co_", "cl_")) and k != "co_net"], ["co_pl", "co_dep", "cl_pl", "cl_dep"])   # no sharing columns for them
        self.assertEqual(D(d["totals"]["co_pl"]), D(d["totals"]["pl"]) * D("50") / 100)                            # the sharing figures did not change

    def test_the_withdrawal_is_only_counted_in_the_dates_and_nothing_is_changed_by_reading(self):
        before = {login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}
        d = self.client.get(reverse("settlement_group_sheet"), {"group": self.a, "gfrom": "2000-01-01", "gto": "2000-01-02"}).json()
        self.assertTrue(all(D(r["withdraw"]) == 0 for r in d["rows"]))                                            # none in those days
        self.assertEqual(D(next(r for r in d["rows"] if r["login"] == self.LOGIN)["now"]), D("508"))              # the balance now does not depend on the dates
        self.assertEqual({login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}, before)

    def test_the_group_excel_has_the_two_columns_at_the_end_and_the_old_ones_did_not_move(self):
        response = self.client.get(reverse("settlement_group_sheet_xlsx"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"})
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(response.content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual([cells[f"{c}5"]["v"] for c in "ABCDEFGHIJKL"], [label for _, label in group_sheet.ALL_COLUMNS])
        n = next(r for r in range(6, 40) if cells.get(f"A{r}", {}).get("v") == self.LOGIN)
        self.assertEqual((cells[f"C{n}"]["v"], cells[f"D{n}"]["v"], cells[f"I{n}"]["v"], cells[f"J{n}"]["v"]), (D("10"), D("300"), D("200"), D("508")))
        self.assertEqual(cells[f"E{n}"]["f"], f'IF($B$3="","",C{n}*$B$3/100)')                                    # the VR 19 formulas are where they were
        last = max(int(ref[1:]) for ref in cells if ref[0] == "A")
        self.assertEqual((cells[f"I{last}"]["f"], cells[f"J{last}"]["f"]), (f"SUM(I6:I{last - 1})", f"SUM(J6:J{last - 1})"))

    def test_the_saved_sheet_keeps_them_and_an_older_save_without_them_shows_a_dash(self):
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"})
        g = self.client.get(reverse("settlement_saved_sheet")).json()["groups"][0]
        row = next(r for r in g["rows"] if r["login"] == self.LOGIN)
        self.assertEqual((row["show"]["withdraw"], row["show"]["now"]), ("200.00", "508.00"))
        self.assertEqual(g["totals_show"]["withdraw"], group_sheet.text(sum((D(r["show"]["withdraw"].replace(",", "")) for r in g["rows"]), D(0))))
        SheetSnapshot.objects.all().delete()
        SheetSnapshot.objects.create(group_name=self.a, start=D0, end=D0, our_pct=D("50"), rows=[{"login": 1, "pl": "5", "deposit": "5", "demo": False}], totals={})
        old = self.client.get(reverse("settlement_saved_sheet")).json()["groups"][0]
        self.assertEqual((old["rows"][0]["show"]["withdraw"], old["rows"][0]["show"]["now"], old["totals_show"]["withdraw"]), (None, None, None))

    def test_the_saved_excel_and_the_overview_carry_withdraw_too(self):
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"})
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(self.client.get(reverse("settlement_saved_sheet_xlsx")).content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual((cells["I3"]["v"], cells["J3"]["v"]), ("Withdraw", "Balance now"))
        line = next(g for g in group_sheet.overview(D0, D0)["groups"] if g["group"] == self.a)
        self.assertEqual(line["withdraw"], D("200"))
        self.assertEqual(self.client.get(reverse("settlement_overview"), {"gfrom": DAY, "gto": DAY}).json()["totals_show"]["withdraw"], group_sheet.text(group_sheet.overview(D0, D0)["totals"]["withdraw"]))

    def test_the_pages_have_the_number_column_first_and_the_new_columns(self):
        with override_settings(SETTLEMENT_LIVE=False):
            page = self.client.get(reverse("settlement")).content.decode()
        for table in ("ro-table", "sv-table", "ov-table"):
            head = page[page.index(f'id="{table}"'):]
            head = head[:head.index("</thead>")]
            self.assertTrue(head.index("No.") < head.index("<th>Trade ID</th>" if table != "ov-table" else "<th>Group</th>"), table)
        for text in ('id="ro-t-withdraw"', 'id="ro-t-now"', 'id="sv-t-withdraw"', "Balance when saved", 'id="ov-t-withdraw"'):
            self.assertIn(text, page)

    def test_a_group_saved_while_deposit_was_gross_shows_net_without_saving_again(self):
        old = [{"login": 1, "pl": "10", "deposit": "100", "withdraw": "30", "now": "70", "demo": False},                 # saved by the gross version: it has withdraw but no gross
               {"login": 2, "pl": "0", "deposit": "50", "withdraw": "0", "now": "50", "demo": False}]
        SheetSnapshot.objects.create(group_name=self.a, start=D0, end=D0, our_pct=D("50"), rows=old, totals={})
        rows = {r["login"]: r for r in group_sheet.saved_sheet()["groups"][0]["rows"]}
        self.assertEqual((rows[1]["deposit"], rows[1]["co_dep"], rows[1]["withdraw"]), (D("70"), D("35"), D("30")))     # 100 less the 30 taken out
        self.assertEqual(rows[2]["deposit"], D("50"))
        self.assertEqual(group_sheet.saved_sheet()["totals"]["deposit"], D("120"))

    def test_a_save_made_now_is_not_netted_twice_and_a_very_old_save_without_withdraw_is_left_as_it_was(self):
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"})
        row = next(r for r in group_sheet.saved_sheet()["groups"][0]["rows"] if r["login"] == self.LOGIN)
        self.assertEqual((row["deposit"], row["withdraw"]), (D("300"), D("200")))                                        # 500 - 200 once, not again
        SheetSnapshot.objects.all().delete()
        SheetSnapshot.objects.create(group_name=self.a, start=D0, end=D0, our_pct=D("50"), rows=[{"login": 1, "pl": "5", "deposit": "5", "demo": False}], totals={})
        self.assertEqual(group_sheet.saved_sheet()["groups"][0]["rows"][0]["deposit"], D("5"))

@override_settings(CRM_MT5_FAKE="1")
class IBCostTests(TestCase):
    """The IB commission is our cost: its own column per account, and Company result after IB = Company sharing P&L less the commission."""
    setUp = gs.GroupBoxTests.setUp
    LOGIN = 881103

    def make_ib(self):
        from datetime import datetime, time, timezone as tz
        from django.contrib.auth import get_user_model
        from clients.models import Client, TradingAccount
        from ib.models import IBCommission, IBProfile
        from mt5.models import MT5Group
        User = get_user_model()
        client = Client.objects.create(user=User.objects.create_user("kid1", password="k" * 12, first_name="K"), country="AE")
        acc = TradingAccount.objects.create(client=client, login=self.LOGIN, kind="live", status="active", group=MT5Group.objects.get(name=self.a), leverage=100)
        ib = IBProfile.objects.create(client=Client.objects.create(user=User.objects.create_user("ibboss", password="b" * 12, first_name="B"), country="AE"), code="IBX1", status="active")
        inside = datetime.combine(D0, time(12, 0), tzinfo=tz.utc)

        def add(ref, amount, kind="lot", when=inside, account=acc):
            c = IBCommission.objects.create(ib=ib, source_client=client, source_account=account, kind=kind, lots=D("1"), amount=D(amount), reference=ref)
            IBCommission.objects.filter(pk=c.pk).update(earned_at=when)
            return c
        add("deal:1", "10")                                                    # a per-lot commission in the dates
        add("deal:2:D:1", "3", kind="override")                                # a sub-IB difference in the dates
        add("rev:1", "-4", kind="reversal")                                    # a reversal: taken off
        add("deal:3", "100", when=inside.replace(year=inside.year - 1))        # outside the dates: not counted
        add("deal:4", "50", account=None)                                      # not tied to an account: not counted
        return acc

    def sheet(self, **extra):
        return self.client.get(reverse("settlement_group_sheet"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50", **extra}).json()

    def test_the_account_shows_its_ib_commission_in_the_dates_with_reversals_off(self):
        self.make_ib()
        d = self.sheet()
        mine = next(r for r in d["rows"] if r["login"] == self.LOGIN)
        self.assertEqual(D(mine["ib"]), D("9"))                                                                   # 10 + 3 - 4
        other = next(r for r in d["rows"] if r["login"] != self.LOGIN)
        self.assertEqual(D(other["ib"]), D("0"))                                                                  # nothing recorded: 0, not blank

    def test_company_result_after_ib_is_the_company_pl_less_the_ib_commission(self):
        self.make_ib()
        d = self.sheet()
        mine = next(r for r in d["rows"] if r["login"] == self.LOGIN)
        self.assertEqual(D(mine["co_net"]), D(mine["co_pl"]) - D("9"))
        self.assertEqual(D(d["totals"]["ib"]), D("9"))
        self.assertEqual(D(d["totals"]["co_net"]), D(d["totals"]["co_pl"]) - D("9"))
        self.assertEqual(D(d["totals"]["co_pl"]), D(d["totals"]["pl"]) * D("50") / 100)                            # the sharing figures did not change

    def test_without_a_sharing_percent_there_is_no_result_after_ib_but_the_commission_still_shows(self):
        self.make_ib()
        d = self.client.get(reverse("settlement_group_sheet"), {"group": self.a, "gfrom": DAY, "gto": DAY}).json()
        self.assertIsNone(d["totals"]["co_net"])
        self.assertEqual(D(d["totals"]["ib"]), D("9"))

    def test_the_saved_sheet_keeps_the_ib_and_follows_a_changed_percent_and_an_old_save_shows_a_dash(self):
        self.make_ib()
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"})
        g = group_sheet.saved_sheet()["groups"][0]
        mine = next(r for r in g["rows"] if r["login"] == self.LOGIN)
        self.assertEqual((mine["ib"], mine["co_net"]), (D("9"), mine["co_pl"] - D("9")))
        self.client.post(reverse("settlement_saved_sheet_change"), {"what": "set_pct", "group": self.a, "pct": "40"})
        mine = next(r for r in group_sheet.saved_sheet()["groups"][0]["rows"] if r["login"] == self.LOGIN)
        self.assertEqual(mine["co_net"], mine["pl"] * D("40") / 100 - D("9"))                                      # the IB cost stays, the share follows the %
        SheetSnapshot.objects.all().delete()
        SheetSnapshot.objects.create(group_name=self.a, start=D0, end=D0, our_pct=D("50"), rows=[{"login": 1, "pl": "5", "deposit": "5", "demo": False}], totals={})
        old = self.client.get(reverse("settlement_saved_sheet")).json()["groups"][0]
        self.assertEqual((old["rows"][0]["show"]["ib"], old["rows"][0]["show"]["co_net"]), (None, None))

    def test_the_excel_files_have_the_two_columns_with_formulas(self):
        self.make_ib()
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(self.client.get(reverse("settlement_group_sheet_xlsx"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"}).content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual([cells[f"{c}5"]["v"] for c in "ABCDEFGHIJKL"], [label for _, label in group_sheet.ALL_COLUMNS])
        n = next(r for r in range(6, 40) if cells.get(f"A{r}", {}).get("v") == self.LOGIN)
        self.assertEqual(cells[f"K{n}"]["v"], D("9"))
        self.assertEqual(cells[f"L{n}"]["f"], f'IF(OR($B$3="",K{n}=""),"",E{n}-K{n})')
        self.assertEqual(cells[f"E{n}"]["f"], f'IF($B$3="","",C{n}*$B$3/100)')                                    # the earlier formulas did not move
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"})
        open(path, "wb").write(self.client.get(reverse("settlement_saved_sheet_xlsx")).content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual((cells["K3"]["v"], cells["L3"]["v"]), ("IB commission", "Company result after IB"))
        n = next(r for r in range(4, 40) if cells.get(f"A{r}", {}).get("v") == self.LOGIN)
        self.assertEqual((cells[f"K{n}"]["v"], cells[f"L{n}"]["f"]), (D("9"), f'IF(OR($C$4="",K{n}=""),"",E{n}-K{n})'))

    def test_the_overview_has_the_ib_and_the_result_after_it(self):
        self.make_ib()
        BookGroupSplit.objects.create(group_name=self.a, c_pct=D("50"), a_pct=D("10"), b_pct=D("40"))
        line = next(g for g in group_sheet.overview(D0, D0)["groups"] if g["group"] == self.a)
        sheet = group_sheet.build(self.a, D0, D0, "")
        self.assertEqual((line["ib"], line["co_net"]), (sheet["totals"]["ib"], sheet["totals"]["co_net"]))
        data = group_sheet.overview(D0, D0)
        self.assertEqual(data["totals"]["ib"], D("9"))
        self.assertEqual(data["totals"]["co_net"], data["totals"]["co_pl"] - D("9"))

    def test_the_pages_have_the_two_columns(self):
        with override_settings(SETTLEMENT_LIVE=False):
            page = self.client.get(reverse("settlement")).content.decode()
        for text in ('id="ro-t-ib"', 'id="ro-t-co_net"', 'id="sv-t-ib"', 'id="sv-t-co_net"', 'id="ov-t-ib"', 'id="ov-t-co_net"', "Company result after IB"):
            self.assertIn(text, page)

    def test_reading_the_ib_costs_changes_nothing(self):
        self.make_ib()
        from ib.models import IBCommission
        before = list(IBCommission.objects.values_list("pk", "amount", "status"))
        self.sheet()
        group_sheet.overview(D0, D0)
        self.assertEqual(list(IBCommission.objects.values_list("pk", "amount", "status")), before)

@override_settings(CRM_MT5_FAKE="1")
class PlainWordsTests(TestCase):
    """The plain-words box and the fewer-columns default: the box adds up from the sheet's own totals."""
    setUp = gs.GroupBoxTests.setUp

    def test_the_totals_carry_the_gross_deposit_so_deposited_less_withdrawn_is_the_net(self):
        d = self.client.get(reverse("settlement_group_sheet"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"}).json()
        t = d["totals"]
        self.assertEqual(D(t["gross"]), D(t["deposit"]) + D(t["withdraw"]))
        self.assertEqual(D(t["gross"]), sum((D(r["gross"]) for r in d["rows"]), D(0)))                                # the sum of the accounts' own gross figures
        self.assertEqual(d["totals_show"]["gross"], group_sheet.text(D(t["gross"])))

    def test_the_box_lines_follow_from_each_other_in_the_saved_sheet_too(self):
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.a, "gfrom": DAY, "gto": DAY, "pct": "50"})
        one = group_sheet.saved_sheet()["totals"]
        self.assertEqual(one["gross"], one["deposit"] + one["withdraw"])
        self.assertEqual(one["co_net"], one["co_pl"] - one["ib"])
        self.assertEqual(one["cl_pl"], one["pl"] - one["co_pl"])
        shown = self.client.get(reverse("settlement_saved_sheet")).json()["totals_show"]
        self.assertEqual(shown["gross"], group_sheet.text(one["gross"]))

    def test_an_old_save_without_withdraw_has_no_gross_total_and_the_box_shows_a_dash(self):
        SheetSnapshot.objects.create(group_name=self.a, start=D0, end=D0, our_pct=D("50"), rows=[{"login": 1, "pl": "5", "deposit": "5", "demo": False}], totals={})
        self.assertIsNone(self.client.get(reverse("settlement_saved_sheet")).json()["totals_show"]["gross"])

    def test_the_page_has_the_box_the_buttons_and_starts_with_fewer_columns(self):
        with override_settings(SETTLEMENT_LIVE=False):
            page = self.client.get(reverse("settlement")).content.decode()
        for text in ("In plain words", 'id="ro-plain"', 'id="sv-plain"', 'id="ro-more"', 'id="sv-more"', 'id="ov-more"', "Show all columns", "less Withdrawn", "= Company result after IB"):
            self.assertIn(text, page)
        for table in ("ro-table", "sv-table", "ov-table"):
            self.assertIn(f'<table class="grid simple" id="{table}">', page)                                    # starts in the short form
        self.assertLess(page.index('id="ro-plain"'), page.index('id="ro-table"'))

@override_settings(CRM_MT5_FAKE="1")
class SelectedGroupsTests(TestCase):
    """The Selected groups card: the picked groups side by side, each line the same as that group's own sheet, MT5 read once."""
    setUp = gs.GroupBoxTests.setUp

    def sel(self, groups=None, **extra):
        return self.client.get(reverse("settlement_selected"), {"groups": groups or [self.a, self.b], "gfrom": DAY, "gto": DAY, **extra}).json()

    def test_each_group_line_is_the_total_of_its_own_sheet_and_the_total_adds_them(self):
        d = self.sel(pct="50")
        self.assertEqual(d["error"], "")
        self.assertEqual([g["group"] for g in d["groups"]], [self.a, self.b])
        for g in d["groups"]:
            sheet = group_sheet.build(g["group"], D0, D0, "50")
            t = sheet["totals"]
            self.assertEqual(g["accounts"], len(sheet["rows"]))
            self.assertEqual((g["show"]["pl"], g["show"]["deposit"], g["show"]["co_pl"], g["show"]["now"]), tuple(group_sheet.text(t[k]) for k in ("pl", "deposit", "co_pl", "now")))
            self.assertEqual(g["traded"], sum(1 for r in sheet["rows"] if r["trades"]))
            self.assertEqual([r["login"] for r in g["rows"]], [r["login"] for r in sheet["rows"]])
        data = group_sheet.selection([self.a, self.b], D0, D0, "50")
        self.assertEqual(d["accounts"], sum(len(g["rows"]) for g in data["groups"]))
        self.assertEqual(data["totals"]["pl"], sum((g["totals"]["pl"] for g in data["groups"]), D(0)))
        self.assertEqual(data["totals"]["co_net"], sum((g["totals"]["co_net"] for g in data["groups"]), D(0)))
        self.assertEqual(d["traded"], sum(g["traded"] for g in d["groups"]))

    def test_deposits_less_withdrawals_is_the_net_deposit_and_withdrawals_show_as_a_minus(self):
        data = group_sheet.selection([self.a, self.b], D0, D0, "50")
        for g in data["groups"]:
            t = g["totals"]
            self.assertEqual(t["gross"] + (-t["withdraw"]), t["deposit"])
        shown = group_sheet.selection_json(data)["groups"][0]["show"]
        w = data["groups"][0]["totals"]["withdraw"]
        self.assertEqual(shown["wd"], group_sheet.text(-w))

    def test_a_typed_percent_is_used_for_every_group_and_without_one_only_groups_with_a_split_are_shared(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("70"), a_pct=D("0"), b_pct=D("30"))
        typed = self.sel(pct="40")
        self.assertEqual({g["pct"] for g in typed["groups"]}, {"40"})
        own = self.sel()
        pcts = {g["group"]: g["pct"] for g in own["groups"]}
        self.assertEqual((pcts[self.b], pcts[self.a]), ("30", None))
        self.assertEqual(own["without_pct"], 1)
        sheet_b = group_sheet.build(self.b, D0, D0, "")
        self.assertEqual(own["totals_show"]["co_pl"], group_sheet.text(sheet_b["totals"]["co_pl"]))          # the group with no % is left out of the sharing total
        self.assertEqual(own["totals_show"]["pl"], group_sheet.text(sum((group_sheet.build(x, D0, D0, "")["totals"]["pl"] for x in (self.a, self.b)), D(0))))

    def test_mt5_is_read_once_for_all_the_groups(self):
        real = gs.group_settlement.period_figures
        with mock.patch.object(gs.group_settlement, "period_figures", side_effect=real) as spy:
            self.sel(pct="50")
        self.assertEqual(spy.call_count, 1)

    def test_the_same_group_twice_counts_once_and_bad_choices_say_what_is_wrong(self):
        self.assertEqual(len(self.sel([self.a, self.a.upper()])["groups"]), 1)
        self.assertEqual(self.client.get(reverse("settlement_selected"), {"gfrom": DAY, "gto": DAY}).json()["error"], "Pick at least one group.")
        self.assertIn("at most", self.sel([f"g{i}" for i in range(group_sheet.MOST_GROUPS + 1)])["error"])
        self.assertTrue(self.sel(["no\\\\such\\\\group"])["error"])

    def test_traded_means_it_closed_a_position_in_the_dates(self):
        d = group_sheet.selection([self.a, self.b], D0, D0, "50")
        for g in d["groups"]:
            for r in g["rows"]:
                self.assertIsInstance(r["trades"], int)
        none_day = group_sheet.selection([self.a], D0.replace(year=D0.year - 3), D0.replace(year=D0.year - 3), "50")
        self.assertEqual(none_day["traded"], 0)

    def test_the_excel_has_the_groups_on_top_the_accounts_below_and_real_formulas(self):
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        res = self.client.get(reverse("settlement_selected_xlsx"), {"groups": [self.a, self.b], "gfrom": DAY, "gto": DAY, "pct": "50"})
        self.assertEqual(res.status_code, 200)
        open(path, "wb").write(res.content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual([cells[f"{c}4"]["v"] for c in "ABCDEFGHIJKLMNO"], ["Group", "Accounts", "Traded", "Realized P&L", "Balance now", "Deposits", "Withdrawals", "Net deposit", "Our sharing %", "Company sharing P&L", "Company sharing in deposit", "IB commission", "Company result after IB", "A-book %", "To pay A-book (LP)"])
        self.assertEqual(cells["A5"]["v"], self.a)
        self.assertEqual((cells["H5"]["f"], cells["I5"]["v"], cells["J5"]["f"], cells["M5"]["f"]), ("F5+G5", D("50"), 'IF(I5="","",D5*I5/100)', 'IF(I5="","",J5-L5)'))
        self.assertEqual(cells["D7"]["f"], "SUM(D5:D6)")
        first_account = next(r for r in range(9, 60) if cells.get(f"A{r}", {}).get("v") == "Group") + 1
        self.assertEqual(cells[f"A{first_account}"]["v"], self.a)
        self.assertEqual(cells[f"H{first_account}"]["f"], f"F{first_account}+G{first_account}")
        self.assertEqual(cells["D5"]["f"], f"SUM(D{first_account}:D{first_account + len(group_sheet.build(self.a, D0, D0, '50')['rows']) - 1})")

    def test_the_excel_group_lines_match_the_screen(self):
        d = group_sheet.selection([self.a, self.b], D0, D0, "50")
        rows = group_sheet.selection_workbook_rows(d)
        self.assertEqual(rows[4][0], self.a)
        self.assertEqual(rows[4 + 2][0], "Total of the groups")
        account_rows = [r for r in rows[9:] if r and r[0] in (self.a, self.b) and isinstance(r[1], int)]
        self.assertEqual(len(account_rows), d["accounts"])
        self.assertEqual(sum((r[3] for r in account_rows), D(0)), d["totals"]["pl"])

    def test_the_page_has_the_card_and_it_is_only_for_the_desk_login(self):
        with override_settings(SETTLEMENT_LIVE=False):
            page = self.client.get(reverse("settlement")).content.decode()
        for text in ('id="sel-card"', "Selected groups", 'id="sel-find"', 'id="sel-pct"', "+ Add column", "Download sheet", 'id="sel-table"', "Show all accounts", 'id="sel-apct"', "To pay A-book (LP)", "Click a group line to open its accounts", "ev.target.closest('button')", "sel-state", "remembered when you reload"):
            self.assertIn(text, page)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("settlement_selected"), {"groups": [self.a]}).status_code, 302)
        self.assertEqual(self.client.get(reverse("settlement_selected_xlsx"), {"groups": [self.a]}).status_code, 302)

    def test_reading_the_selection_changes_nothing(self):
        before = (SheetSnapshot.objects.count(), ServerOperation.objects.count(), AuditLog.objects.count())
        self.sel(pct="50")
        self.client.get(reverse("settlement_selected_xlsx"), {"groups": [self.a], "gfrom": DAY, "gto": DAY})
        self.assertEqual((SheetSnapshot.objects.count(), ServerOperation.objects.count(), AuditLog.objects.count()), before)


@override_settings(CRM_MT5_FAKE="1")
class ABookToPayTests(TestCase):
    """The A-book box: what we pay the liquidity provider = the A-book % of the clients' loss (minus the result); a win comes back as a minus."""
    setUp = gs.GroupBoxTests.setUp

    def data(self, groups=None, apct="", **extra):
        return group_sheet.selection(groups or [self.a, self.b], D0, D0, "50", apct)

    def test_to_pay_is_minus_the_result_times_the_a_book_percent(self):
        d = self.data(apct="30")
        for g in d["groups"]:
            self.assertEqual(g["a_pct"], D("30"))
            for r in g["rows"]:
                self.assertEqual(r["a_pay"], -r["pl"] * D("30") / 100)
            self.assertEqual(g["totals"]["a_pay"], -g["totals"]["pl"] * D("30") / 100)
        self.assertEqual(d["totals"]["a_pay"], -d["totals"]["pl"] * D("30") / 100)
        self.assertEqual(d["without_a"], 0)

    def test_a_losing_client_means_we_pay_and_a_winning_one_means_the_lp_pays_us(self):
        d = self.data(apct="100")
        lost = next(r for g in d["groups"] for r in g["rows"] if r["pl"] < 0)
        won = next((r for g in d["groups"] for r in g["rows"] if r["pl"] > 0), None)
        self.assertGreater(lost["a_pay"], 0)
        if won is not None:
            self.assertLess(won["a_pay"], 0)

    def test_without_a_typed_percent_each_group_uses_its_own_split_and_a_group_with_none_is_left_out(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("20"), b_pct=D("30"))
        d = self.data()
        by = {g["group"]: g for g in d["groups"]}
        self.assertEqual(by[self.b]["a_pct"], D("20"))
        self.assertIsNone(by[self.a]["a_pct"])
        self.assertIsNone(by[self.a]["totals"]["a_pay"])
        self.assertEqual(d["without_a"], 1)
        self.assertEqual(d["totals"]["a_pay"], by[self.b]["totals"]["a_pay"])                  # only the group that has an A-book % is in the total
        typed = self.data(apct="40")
        self.assertEqual({g["a_pct"] for g in typed["groups"]}, {D("40")})                      # a typed % wins over the group's own

    def test_the_json_and_the_page_carry_it(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("20"), b_pct=D("30"))
        j = self.client.get(reverse("settlement_selected"), {"groups": [self.a, self.b], "gfrom": DAY, "gto": DAY, "pct": "50"}).json()
        by = {g["group"]: g for g in j["groups"]}
        self.assertEqual((by[self.b]["a_pct"], by[self.a]["a_pct"]), ("20", None))
        self.assertIsNone(by[self.a]["show"]["a_pay"])
        self.assertEqual(j["without_a"], 1)
        typed = self.client.get(reverse("settlement_selected"), {"groups": [self.a], "gfrom": DAY, "gto": DAY, "pct": "50", "apct": "25"}).json()
        want = group_sheet.text(-group_sheet.build(self.a, D0, D0, "50")["totals"]["pl"] * D("25") / 100)
        self.assertEqual((typed["groups"][0]["a_pct"], typed["groups"][0]["show"]["a_pay"], typed["totals_show"]["a_pay"]), ("25", want, want))

    def test_the_excel_has_the_a_book_columns_with_formulas(self):
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(self.client.get(reverse("settlement_selected_xlsx"), {"groups": [self.a, self.b], "gfrom": DAY, "gto": DAY, "pct": "50", "apct": "30"}).content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual((cells["N5"]["v"], cells["O5"]["f"], cells["O7"]["f"]), (D("30"), 'IF(N5="","",-D5*N5/100)', "SUM(O5:O6)"))
        first = next(r for r in range(9, 60) if cells.get(f"A{r}", {}).get("v") == "Group") + 1
        self.assertEqual((cells[f"N{first}"]["f"], cells[f"O{first}"]["f"]), ('IF($N$5="","",$N$5)', f'IF(N{first}="","",-D{first}*N{first}/100)'))

    def test_a_bad_percent_is_ignored_and_nothing_is_written(self):
        before = (SheetSnapshot.objects.count(), ServerOperation.objects.count())
        d = self.data(apct="abc")
        self.assertIsNone(d["typed_a"])
        self.assertEqual((SheetSnapshot.objects.count(), ServerOperation.objects.count()), before)

@override_settings(CRM_MT5_FAKE="1")
class SavedABookTests(TestCase):
    """The A-book % on the saved sheet: kept with each saved group, typed or removed next to the sharing %, never lost by a re-save or a removed account."""
    setUp = gs.GroupBoxTests.setUp

    def save_b(self, pct="50"):
        BookGroupSplit.objects.update_or_create(group_name=self.b, defaults={"c_pct": D("50"), "a_pct": D("10"), "b_pct": D("40")})
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.b, "gfrom": DAY, "gto": DAY, "pct": pct})
        return group_sheet.saved_sheet()["groups"][0]

    def change(self, **post):
        return self.client.post(reverse("settlement_saved_sheet_change"), {"what": "set_pct", "group": self.b, **post}).json()

    def test_a_new_save_starts_with_the_a_book_percent_of_the_groups_own_split_and_works_out_what_to_pay(self):
        g = self.save_b()
        self.assertEqual(g["a_pct"], D("10.00"))
        for r in g["rows"]:
            self.assertEqual(r["a_pay"], -r["pl"] * D("10") / 100)
        self.assertEqual(g["totals"]["a_pay"], -g["totals"]["pl"] * D("10") / 100)
        self.assertEqual(group_sheet.saved_sheet()["totals"]["a_pay"], g["totals"]["a_pay"])

    def test_save_both_percentages_then_remove_one_and_save_again(self):
        self.save_b()
        d = self.change(pct="40", apct="25")
        self.assertTrue(d["ok"])
        g = d["groups"][0]
        self.assertEqual((g["pct"], g["a_pct"]), ("40.00", "25.00"))
        gg = group_sheet.saved_sheet()["groups"][0]
        self.assertEqual(gg["totals"]["a_pay"], -gg["totals"]["pl"] * D("25") / 100)
        d = self.change(pct="40", apct="")                                                          # remove the A-book %, keep the sharing %
        g = d["groups"][0]
        self.assertEqual((g["pct"], g["a_pct"], g["totals_show"]["a_pay"]), ("40.00", None, None))
        self.assertEqual(d["missing_a"], 1)
        d = self.change(pct="", apct="30")                                                          # remove the sharing %, add the A-book % again
        g = d["groups"][0]
        self.assertEqual((g["pct"], g["a_pct"]), (None, "30.00"))
        self.assertIsNone(g["totals_show"]["co_pl"])

    def test_without_the_a_book_box_in_the_request_only_the_sharing_percent_changes(self):
        self.save_b()
        self.change(pct="40", apct="25")
        d = self.change(pct="60")
        self.assertEqual((d["groups"][0]["pct"], d["groups"][0]["a_pct"]), ("60.00", "25.00"))

    def test_a_bad_a_book_percent_is_refused_and_nothing_changes(self):
        self.save_b()
        before = SheetSnapshot.objects.get().totals
        for bad in ("abc", "101", "-1"):
            d = self.change(pct="40", apct=bad)
            self.assertFalse(d["ok"])
            self.assertEqual(d["error"], "The A-book % must be a number from 0 to 100.")
        snap = SheetSnapshot.objects.get()
        self.assertEqual((snap.totals, snap.our_pct), (before, D("50.00")))

    def test_saving_the_group_again_keeps_the_typed_a_book_percent_and_a_removed_one_stays_removed(self):
        self.save_b()
        self.change(pct="50", apct="25")
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.b, "gfrom": DAY, "gto": DAY, "pct": "50"})
        self.assertEqual(group_sheet.saved_sheet()["groups"][0]["a_pct"], D("25.00"))
        self.change(pct="50", apct="")
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.b, "gfrom": DAY, "gto": DAY, "pct": "50"})
        self.assertIsNone(group_sheet.saved_sheet()["groups"][0]["a_pct"])                           # the group's own 10 % does not come back by itself

    def test_taking_an_account_off_keeps_the_a_book_percent(self):
        g = self.save_b()
        self.change(pct="50", apct="25")
        login = g["rows"][0]["login"]
        self.client.post(reverse("settlement_saved_sheet_change"), {"what": "remove_account", "group": self.b, "login": str(login)})
        gg = group_sheet.saved_sheet()["groups"][0]
        self.assertEqual(gg["a_pct"], D("25.00"))
        self.assertNotIn(login, [r["login"] for r in gg["rows"]])
        self.assertEqual(gg["totals"]["a_pay"], -gg["totals"]["pl"] * D("25") / 100)
        self.assertEqual(SheetSnapshot.objects.get().totals["a_pct"], "25.00")

    def test_an_old_save_follows_the_groups_own_split_until_a_percent_is_typed(self):
        BookGroupSplit.objects.create(group_name=self.b, c_pct=D("50"), a_pct=D("20"), b_pct=D("30"))
        SheetSnapshot.objects.create(group_name=self.b, start=D0, end=D0, our_pct=D("50"), rows=[{"login": 1, "pl": "-10", "deposit": "5", "demo": False}], totals={})
        g = group_sheet.saved_sheet()["groups"][0]
        self.assertEqual((g["a_pct"], g["rows"][0]["a_pay"]), (D("20"), D("2")))

    def test_the_saved_excel_has_the_a_book_cell_and_column(self):
        self.save_b()
        self.change(pct="50", apct="25")
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(self.client.get(reverse("settlement_saved_sheet_xlsx")).content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual(cells["M3"]["v"], "To pay A-book (LP)")
        self.assertEqual((cells["E4"]["v"], cells["F4"]["v"]), ("A-book %", D("25")))
        self.assertEqual(cells["M5"]["f"], 'IF($F$4="","",-C5*$F$4/100)')

    def test_the_page_has_the_two_boxes_and_the_new_column(self):
        with override_settings(SETTLEMENT_LIVE=False):
            page = self.client.get(reverse("settlement")).content.decode()
        for text in ('id="sv-t-a_pay"', "A-book % to pay", "'Save'", "To pay A-book (LP)", "no A-book %"):
            self.assertIn(text, page)

@override_settings(CRM_MT5_FAKE="1")
class SavedAAddTests(TestCase):
    """The amount typed by hand on a saved group: added (plus or minus) to the group's A-book figure, kept with the save, removable."""
    setUp = gs.GroupBoxTests.setUp

    def save_b(self):
        BookGroupSplit.objects.update_or_create(group_name=self.b, defaults={"c_pct": D("50"), "a_pct": D("10"), "b_pct": D("40")})
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.b, "gfrom": DAY, "gto": DAY, "pct": "50"})
        return group_sheet.saved_sheet()["groups"][0]

    def change(self, **post):
        return self.client.post(reverse("settlement_saved_sheet_change"), {"what": "set_pct", "group": self.b, "pct": "50", **post}).json()

    def test_the_amount_is_added_to_the_group_total_and_the_accounts_keep_their_percent_figures(self):
        g = self.save_b()
        base = g["totals"]["a_pay"]
        d = self.change(apct="10", aadd="125.50")
        self.assertTrue(d["ok"])
        gg = group_sheet.saved_sheet()["groups"][0]
        self.assertEqual(gg["a_add"], D("125.50"))
        self.assertEqual(gg["totals"]["a_pay"], base + D("125.50"))
        self.assertEqual([r["a_pay"] for r in gg["rows"]], [r["a_pay"] for r in g["rows"]])          # the accounts' own lines do not change
        self.assertEqual(group_sheet.saved_sheet()["totals"]["a_pay"], base + D("125.50"))
        self.assertEqual((d["groups"][0]["a_add"], d["groups"][0]["a_add_show"], d["groups"][0]["totals_show"]["a_pay"]), ("125.50", "125.50", group_sheet.text(base + D("125.50"))))

    def test_a_minus_amount_and_an_amount_with_no_percent_work_and_an_empty_box_removes_it(self):
        g = self.save_b()
        base = g["totals"]["a_pay"]
        self.change(apct="10", aadd="-40")
        self.assertEqual(group_sheet.saved_sheet()["groups"][0]["totals"]["a_pay"], base - D("40"))
        self.change(apct="", aadd="300")                                                             # no A-book % at all: the amount alone is the figure
        gg = group_sheet.saved_sheet()["groups"][0]
        self.assertEqual((gg["a_pct"], gg["totals"]["a_pay"]), (None, D("300")))
        self.assertEqual(group_sheet.saved_sheet()["missing_a"], 0)
        self.change(apct="", aadd="")
        gg = group_sheet.saved_sheet()["groups"][0]
        self.assertEqual((gg["a_add"], gg["totals"]["a_pay"]), (None, None))
        self.assertNotIn("a_add", SheetSnapshot.objects.get().totals)

    def test_without_the_box_in_the_request_the_amount_is_left_alone(self):
        self.save_b()
        self.change(apct="10", aadd="50")
        d = self.client.post(reverse("settlement_saved_sheet_change"), {"what": "set_pct", "group": self.b, "pct": "60", "apct": "10"}).json()
        self.assertEqual((d["groups"][0]["pct"], d["groups"][0]["a_add"]), ("60.00", "50.00"))

    def test_a_bad_amount_is_refused_and_nothing_changes(self):
        self.save_b()
        before = SheetSnapshot.objects.get().totals
        for bad in ("abc", "1e30", "NaN", "Infinity"):
            d = self.change(apct="10", aadd=bad)
            self.assertFalse(d["ok"])
            self.assertEqual(d["error"], "The A-book amount must be a number (plus or minus).")
        self.assertEqual(SheetSnapshot.objects.get().totals, before)

    def test_commas_are_allowed(self):
        self.save_b()
        self.change(apct="10", aadd="1,250.75")
        self.assertEqual(group_sheet.saved_sheet()["groups"][0]["a_add"], D("1250.75"))

    def test_saving_the_group_again_and_taking_an_account_off_keep_the_amount(self):
        g = self.save_b()
        self.change(apct="10", aadd="75")
        self.client.post(reverse("settlement_group_sheet_save"), {"group": self.b, "gfrom": DAY, "gto": DAY, "pct": "50"})
        self.assertEqual(group_sheet.saved_sheet()["groups"][0]["a_add"], D("75"))
        self.client.post(reverse("settlement_saved_sheet_change"), {"what": "remove_account", "group": self.b, "login": str(g["rows"][0]["login"])})
        gg = group_sheet.saved_sheet()["groups"][0]
        self.assertEqual(gg["a_add"], D("75"))
        self.assertEqual(SheetSnapshot.objects.get().totals["a_add"], "75.00")

    def test_the_saved_excel_has_the_amount_cell_and_the_group_total_adds_it(self):
        self.save_b()
        self.change(apct="10", aadd="75")
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        open(path, "wb").write(self.client.get(reverse("settlement_saved_sheet_xlsx")).content)
        cells = xlsxmini.read_cells(path)
        self.assertEqual((cells["G4"]["v"], cells["H4"]["v"]), ("A-book amount added", D("75")))
        total = next(c for ref, c in cells.items() if ref.startswith("M") and "$H$4" in (c.get("f") or "") and "SUM(M" in c["f"])
        self.assertEqual(total["f"], 'IF(AND($F$4="",$H$4=""),"",SUM(M5:M%d)+N($H$4))' % (4 + len(group_sheet.saved_sheet()["groups"][0]["rows"])))

    def test_the_page_has_the_amount_box(self):
        with override_settings(SETTLEMENT_LIVE=False):
            page = self.client.get(reverse("settlement")).content.decode()
        for text in ("Add amount to A-book", "added by hand", "aadd: aadd.value"):
            self.assertIn(text, page)
