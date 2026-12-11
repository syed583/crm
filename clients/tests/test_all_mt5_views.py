"""Every MT5 group and every MT5 account shows in the CRM, read only: groups with or without a product,
accounts of CRM clients and accounts that exist only on MT5, with search and filters on both pages."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, TradingAccount
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, _FAKE_POSITIONS, PositionInfo
from mt5.models import GroupMapping, ProductTier
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class AllGroupsAndAccountsTests(TestCase):
    def setUp(self):
        cache.clear()
        import_groups(SAMPLE, "json")
        names = [g["name"] for g in SAMPLE["groups"]]
        self.mapped_name, self.loose_name = names[0], names[1]
        self.mapped = GroupMapping.objects.get(group__name=self.mapped_name)
        self.mapped.product = ProductTier.objects.create(name="Standard STG Test")
        self.mapped.kind = "live"
        self.mapped.save()
        self.loose = GroupMapping.objects.get(group__name=self.loose_name)
        GroupMapping.objects.exclude(pk=self.mapped.pk).update(product=None)
        u = get_user_model().objects.create_user("bob", password="p" * 12, first_name="Bob", last_name="Khan", email="bob@x.io")
        self.c = Client.objects.create(user=u, country="AE", phone="+971500000", kyc_status="approved")
        _FAKE_ACCOUNTS[881001] = {"name": "Bob Khan", "email": "bob@x.io", "group": self.mapped_name, "leverage": 100, "balance": 1000.0, "credit": 50.0, "deals": []}
        _FAKE_ACCOUNTS[881002] = {"name": "Walk In", "email": "", "group": self.loose_name, "leverage": 200, "balance": 20.0, "credit": 0.0, "deals": []}
        TradingAccount.objects.create(client=self.c, login=881001, group=self.mapped.group, product=self.mapped.product, kind="live", leverage=100, backend="fake")
        _FAKE_POSITIONS[881001] = [PositionInfo(1, "EURUSD", "buy", 1.0, 1.1, 1.2, -12.5, 0.0, 0, 881001)]
        for k in (881001, 881002):
            self.addCleanup(_FAKE_ACCOUNTS.pop, k, None)
        self.addCleanup(_FAKE_POSITIONS.pop, 881001, None)
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))

    # ---------------------------------------------------------------- groups

    def test_every_group_shows_on_one_page_with_a_no_product_label(self):
        r = self.client.get(reverse("group_mapping"))
        present = GroupMapping.objects.filter(group__present_in_last_import=True).count()
        self.assertEqual(len(r.context["rows"]), present)                  # nothing hidden, nothing on a second page
        self.assertEqual(r.context["pages"], 1)
        self.assertEqual(r.context["group_counts"]["shown"], present)
        self.assertEqual(r.context["group_counts"]["mapped"], 1)
        self.assertEqual(r.context["group_counts"]["no_product"], present - 1)
        self.assertContains(r, "No product &middot;")

    def test_group_filters_mapped_no_product_and_live_demo(self):
        r = self.client.get(reverse("group_mapping"), {"status": "mapped"})
        self.assertEqual([g.name for _, g in r.context["rows"]], [self.mapped_name])
        r = self.client.get(reverse("group_mapping"), {"status": "no_product"})
        self.assertNotIn(self.mapped_name, [g.name for _, g in r.context["rows"]])
        self.assertIn(self.loose_name, [g.name for _, g in r.context["rows"]])
        r = self.client.get(reverse("group_mapping"), {"kind": "live"})
        self.assertTrue(all(f.instance.kind == "live" for f, _ in r.context["rows"]))

    def test_group_search_by_crm_client_name_and_email(self):
        for q in ("bob khan", "bob@x.io", "881001"):
            r = self.client.get(reverse("group_mapping"), {"user": q})
            self.assertEqual([g.name for _, g in r.context["rows"]], [self.mapped_name])

    def test_saving_every_group_at_once_fits_the_form_limit(self):
        from django.conf import settings
        present = GroupMapping.objects.filter(group__present_in_last_import=True).count()
        self.assertGreaterEqual(settings.DATA_UPLOAD_MAX_NUMBER_FIELDS, 400 * 8)
        self.assertGreater(400, present)

    # ---------------------------------------------------------------- accounts

    def test_every_account_with_pl_status_and_product(self):
        r = self.client.get(reverse("staff_mt5_users"))
        self.assertEqual(r.status_code, 200)
        logins = {row["login"] for row in r.context["rows"]}
        self.assertTrue({881001, 881002} <= logins)
        self.assertEqual(r.context["views"]["all"], len(_FAKE_ACCOUNTS))
        row = next(x for x in r.context["rows"] if x["login"] == 881001)
        self.assertEqual((row["profit"], row["status"], row["product"].name), (-12.5, "active", "Standard STG Test"))
        self.assertContains(r, "-12.50")
        self.assertContains(r, "No product")

    def test_crm_view_shows_client_details(self):
        r = self.client.get(reverse("staff_mt5_users"), {"view": "crm"})
        self.assertEqual([x["login"] for x in r.context["rows"]], [881001])
        for text in ("Bob Khan", "bob@x.io", f"User ID {self.c.user_id}", "+971500000", "KYC approved"):
            self.assertContains(r, text)
        self.assertNotContains(r, "881002")

    def test_mt5_only_view_notes_no_email_on_file(self):
        r = self.client.get(reverse("staff_mt5_users"), {"view": "mt5only"})
        logins = [x["login"] for x in r.context["rows"]]
        self.assertIn(881002, logins)
        self.assertNotIn(881001, logins)
        self.assertContains(r, "No email on file in the CRM")
        self.assertEqual(r.context["views"]["crm"] + r.context["views"]["mt5only"], r.context["views"]["all"])

    def test_account_search_and_filters(self):
        for q in ("bob khan", "bob@x.io", "881001", self.mapped_name.lower()):
            r = self.client.get(reverse("staff_mt5_users"), {"q": q})
            self.assertIn(881001, [x["login"] for x in r.context["rows"]], q)
        r = self.client.get(reverse("staff_mt5_users"), {"mapped": "no"})
        self.assertNotIn(881001, [x["login"] for x in r.context["rows"]])
        self.assertIn(881002, [x["login"] for x in r.context["rows"]])
        r = self.client.get(reverse("staff_mt5_users"), {"mapped": "yes"})
        logins = [x["login"] for x in r.context["rows"]]
        self.assertIn(881001, logins)
        self.assertNotIn(881002, logins)                  # other tests may leave fake accounts behind: check only ours
        r = self.client.get(reverse("staff_mt5_users"), {"per": "all"})
        self.assertEqual(len(r.context["rows"]), r.context["views"]["all"])

    def test_pages_only_read_mt5(self):
        from mt5 import manager_service
        calls = []
        orig = manager_service.FakeManagerService.balance_operation if hasattr(manager_service, "FakeManagerService") else None
        if orig:
            manager_service.FakeManagerService.balance_operation = lambda *a, **k: calls.append(a)
            self.addCleanup(setattr, manager_service.FakeManagerService, "balance_operation", orig)
        self.client.get(reverse("staff_mt5_users"), {"view": "crm"})
        self.client.get(reverse("group_mapping"), {"user": "bob"})
        self.assertEqual(calls, [])
