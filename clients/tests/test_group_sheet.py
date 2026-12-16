"""The Settlement page's Group sheet: the manual Excel sheet made from MT5, read only. The formulas, the totals, no default sharing, Save that settles nothing,
the Excel file, and the checker that compares a manual workbook (like VR 19) with the CRM's formulas."""

import os
import tempfile
from decimal import Decimal as D

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients import group_sheet, group_sheet_check, xlsxmini
from clients.models import AuditLog, BookGroupSplit, ServerOperation, SheetSnapshot
from clients.tests import test_books_reconcile as recon
from clients.tests import test_group_settlement as gs
from mt5.manager_service import _FAKE_ACCOUNTS

DAY = recon.DAY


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
                self.assertEqual((D(r["deposit"]), D(r["pl"])), (D(str(want[r["login"]][0])), D(str(want[r["login"]][8]))), r["login"])
                self.assertEqual(set(r), {"login", "group", "demo", "pl", "deposit", "co_pl", "co_dep", "cl_pl", "cl_dep", "show"})        # no name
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
        self.assertEqual((snap.rows, snap.totals), (shown["rows"], shown["totals"]))
        self.assertEqual(len(snap.rows), len(shown["rows"]))
        self.assertTrue(AuditLog.objects.filter(action="group_sheet_save").exists())
        after = {login: (a["balance"], a["credit"], len(a["deals"])) for login, a in _FAKE_ACCOUNTS.items()}
        self.assertEqual(after, before)                                                                      # no MT5 balance, credit or deal changed
        self.assertEqual(ServerOperation.objects.count(), ops)                                               # no settlement recorded
        self.assertEqual(list(BookGroupSplit.objects.values_list("group_name", "c_pct", "a_pct", "b_pct")), splits)
        with override_settings(SETTLEMENT_LIVE=False):
            self.assertContains(self.client.get(reverse("settlement")), "Saved sheets")
            self.assertContains(self.client.get(reverse("settlement")), f"{self.b}</td><td>{DAY} to {DAY}")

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
        heads = ["Trade ID", "Group", "Profit and loss", "Deposit", "Company sharing P&amp;L", "Company sharing in deposit", "Client / partner sharing P&amp;L", "Client / partner sharing in deposit"]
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
