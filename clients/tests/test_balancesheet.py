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
        self.assertEqual((total[4], total[5], total[8], total[9]), ("233.33", "50.0", "18.61", "164.72"))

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
