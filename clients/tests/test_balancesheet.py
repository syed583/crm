"""The A / B balance sheet fills itself from the settlements: CR / DR, the split by the typed %, balances, totals."""

import csv
from io import StringIO
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from clients.models import ServerOperation
from clients.tests.test_settlement import SettlementTests, person
from mt5.manager_service import FakeManagerService, ManagerServiceError, _FAKE_ACCOUNTS


@override_settings(CRM_MT5_FAKE="1")
class BalanceSheetTests(SettlementTests.__bases__[0]):
    def setUp(self):
        super().setUp()
        self.settler = person("sam", "Settlement desk")
        self.client.force_login(self.settler)
        self.sheet = reverse("book_sheet")

    send = SettlementTests.send

    def make(self):
        self.url = reverse("settlement")
        self.send(777, "cr", "200", "slip 1", a_pct="10")
        self.send(777, "dr", "50", "payout 2", a_pct="25")
        self.send(555, "cr", "33.33", "slip 3", a_pct="33.33")

    def test_a_settlement_appears_by_itself_with_its_reference_split_and_balances(self):
        self.assertContains(self.client.get(self.sheet), "No settlement yet")
        self.make()
        page = self.client.get(self.sheet)
        rows = {r["reference"].split()[-2] + " " + r["reference"].split()[-1]: r for r in page.context["rows"]}
        one, two, three = rows["slip 1"], rows["payout 2"], rows["slip 3"]
        self.assertEqual((one["login"], one["cr"], one["dr"], one["a_part"], one["b_part"], float(one["before"]), float(one["after"])),
                         (777, 200.0, 0.0, 20.0, 180.0, 100.0, 300.0))
        self.assertEqual((two["cr"], two["dr"], two["a_part"], two["b_part"], float(two["before"]), float(two["after"])),
                         (0.0, 50.0, -12.5, -37.5, 300.0, 250.0))
        self.assertEqual((three["a_part"], three["b_part"], three["admin"]), (11.11, 22.22, self.settler.pk))
        t = page.context["totals"]
        self.assertEqual((t["cr"], t["dr"], t["net"], t["a_part"], t["b_part"], t["no_pct"]), (233.33, 50.0, 183.33, 18.61, 164.72, 0.0))
        self.assertAlmostEqual(t["a_part"] + t["b_part"], t["net"], places=2)
        mine = {a["login"]: a for a in page.context["accounts"]}
        self.assertEqual((mine[777]["entries"], mine[777]["net"], mine[777]["a_part"], mine[777]["balance"]), (2, 150.0, 7.5, 250.0))
        self.assertContains(page, f"Settlement CR by #{self.settler.pk} slip 1")
        self.assertEqual([r["login"] for r in self.client.get(self.sheet, {"find": "555"}).context["rows"]], [555])

    def test_the_excel_file(self):
        self.make()
        got = self.client.get(self.sheet, {"csv": "1"})
        lines = list(csv.reader(StringIO(got.content.decode("utf-8").lstrip("﻿"))))
        self.assertEqual(lines[0][:6], ["Date", "Account", "Client", "Reference", "Added (CR)", "Withdrawn (DR)"])
        self.assertEqual([x[1] for x in lines[1:4]], ["777", "777", "555"])                   # oldest first
        total = next(x for x in lines if x and x[0] == "TOTAL")
        self.assertEqual((total[4], total[5], total[10], total[11]), ("233.33", "50.0", "18.61", "164.72"))      # A-book and B-book come after the new client / partner columns

    def test_a_refused_settlement_is_not_on_the_sheet(self):
        self.url = reverse("settlement")
        with mock.patch.object(FakeManagerService, "balance_operation", side_effect=ManagerServiceError("no")):
            self.send(555, "cr", "10")
        self.assertEqual(self.client.get(self.sheet).context["rows"], [])

    def test_the_percent_can_be_written_or_corrected_without_moving_money(self):
        self.make()
        old = ServerOperation.objects.get(reference__endswith="slip 1")
        ServerOperation.objects.filter(pk=old.pk).update(a_pct=None)                          # one made before there was a %
        page = self.client.get(self.sheet)
        self.assertEqual(page.context["totals"]["no_pct"], 200.0)
        self.assertContains(page, "no A-book % yet")
        self.client.post(self.sheet, {"row": [old.pk], "a_pct": "50"})
        t = self.client.get(self.sheet).context["totals"]
        self.assertEqual((t["no_pct"], t["a_part"], t["b_part"]), (0.0, 98.61, 84.72))
        self.client.post(self.sheet, {"row": [old.pk], "a_pct": "150"})
        old.refresh_from_db()
        self.assertEqual(float(old.a_pct), 50.0)
        self.assertEqual(_FAKE_ACCOUNTS[777]["balance"], 250.0)

    def test_only_the_settlement_people_get_in(self):
        self.make()
        op = ServerOperation.objects.first()
        self.client.force_login(person("fin", "Finance"))
        for url in (self.sheet, self.sheet + "?csv=1", reverse("pl_sheet")):
            self.assertEqual(self.client.get(url).status_code, 302)
        self.client.post(self.sheet, {"row": [op.pk], "a_pct": "99"})
        self.assertNotEqual(float(ServerOperation.objects.get(pk=op.pk).a_pct), 99.0)

    # ---------------------------------------------------------------- the client / partner share typed with a settlement

    def test_a_settlement_with_a_client_share_is_split_in_three_parts_that_add_up(self):
        self.url = reverse("settlement")
        self.send(777, "cr", "100.01", "slip c", a_pct="30", c_pct="20")
        op = ServerOperation.objects.get()
        self.assertEqual((op.c_pct, op.a_pct), (20, 30))
        page = self.client.get(self.sheet)
        row = page.context["rows"][0]
        self.assertEqual((row["c_pct"], row["a_pct"], row["b_pct"]), (20, 30, 50))
        self.assertEqual(round(row["c_part"] + row["a_part"] + row["b_part"], 2), 100.01)         # the cent lost to rounding goes to the last part
        self.assertEqual((row["c_part"], row["a_part"], row["b_part"]), (20.0, 30.0, 50.01))
        self.assertEqual(row["our_part"], 80.01)                                                   # our sharing = the A-book part + the B-book part = the amount less the client's part
        t = page.context["totals"]
        self.assertEqual((t["c_part"], t["a_part"], t["b_part"], t["our_part"]), (20.0, 30.0, 50.01, 80.01))
        self.assertContains(page, "Our sharing")
        self.assertContains(page, "Client / partner")
        self.assertContains(page, "20 / 30 / 50")

    def test_a_withdrawal_gives_negative_parts_and_an_old_row_without_a_client_share_still_shows(self):
        self.url = reverse("settlement")
        self.send(777, "dr", "50", "payout c", a_pct="40", c_pct="10")
        self.send(777, "cr", "10", "old way", a_pct="25")                                          # no client share typed
        rows = {r["reference"].split()[-1]: r for r in self.client.get(self.sheet).context["rows"]}
        self.assertEqual((rows["c"]["c_part"], rows["c"]["a_part"], rows["c"]["b_part"]), (-5.0, -20.0, -25.0))
        self.assertEqual((rows["way"]["c_pct"], rows["way"]["c_part"], rows["way"]["a_part"], rows["way"]["b_part"]), (None, None, 2.5, 7.5))
        self.assertContains(self.client.get(self.sheet), "- / 25 / 75")

    def test_client_and_a_book_together_over_100_is_refused_and_nothing_moves(self):
        self.url = reverse("settlement")
        page, _ = self.send(777, "cr", "10", "too big", a_pct="70", c_pct="40")
        self.assertContains(page, "together cannot be more than 100")
        self.assertEqual(ServerOperation.objects.count(), 0)
        self.assertEqual(_FAKE_ACCOUNTS[777]["balance"], 100.0)

    def test_the_excel_file_has_the_client_share_columns(self):
        self.url = reverse("settlement")
        self.send(777, "cr", "100", "slip c", a_pct="30", c_pct="20")
        lines = list(csv.reader(StringIO(self.client.get(self.sheet, {"csv": "1"}).content.decode("utf-8").lstrip("\ufeff"))))
        head, row = lines[0], lines[1]
        col = {name: i for i, name in enumerate(head)}
        self.assertEqual([row[col[k]] for k in ("Client / partner %", "A-book %", "B-book %", "Client / partner", "A-book", "B-book", "Our sharing (A + B)")],
                         ["20.00", "30.00", "50.00", "20.0", "30.0", "50.0", "80.0"])

    def test_the_client_share_can_be_written_or_corrected_and_one_row_over_100_changes_nothing(self):
        self.url = reverse("settlement")
        self.send(777, "cr", "100", "slip 1", a_pct="30")
        self.send(777, "cr", "100", "slip 2", a_pct="70")
        one, two = ServerOperation.objects.order_by("pk")
        self.client.post(self.sheet, {"row": [one.pk], "c_pct": "20"})                          # only the client share: the A-book % stays
        one.refresh_from_db()
        self.assertEqual((one.c_pct, one.a_pct), (20, 30))
        page = self.client.post(self.sheet, {"row": [one.pk, two.pk], "c_pct": "40"}, follow=True)
        self.assertContains(page, "more than 100 together. Nothing was changed")
        one.refresh_from_db()
        two.refresh_from_db()
        self.assertEqual((one.c_pct, two.c_pct), (20, None))
        self.client.post(self.sheet, {"row": [one.pk, two.pk], "c_pct": "10", "a_pct": "60"})
        one.refresh_from_db()
        two.refresh_from_db()
        self.assertEqual(((one.c_pct, one.a_pct), (two.c_pct, two.a_pct)), ((10, 60), (10, 60)))
        self.assertEqual(_FAKE_ACCOUNTS[777]["balance"], 300.0)                                    # no money moved by the corrections

    def test_the_owners_example_client_50_a_book_10_b_book_40_our_sharing_50(self):
        self.url = reverse("settlement")
        self.send(777, "cr", "1000", "example", a_pct="10", c_pct="50")
        row = self.client.get(self.sheet).context["rows"][0]
        self.assertEqual((row["c_pct"], row["a_pct"], row["b_pct"]), (50, 10, 40))
        self.assertEqual((row["c_part"], row["a_part"], row["b_part"], row["our_part"]), (500.0, 100.0, 400.0, 500.0))      # pay the client 500, the LP 100, keep 400: ours is 500 in all
