from django.contrib.auth import get_user_model
from clients.tests import make_owner
from django.test import TestCase
from django.urls import reverse

from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption, ProductTier
from mt5.tests.test_importer import SAMPLE


class PortalViewTests(TestCase):
    def setUp(self):
        self.user = make_owner(get_user_model().objects.create_user("tester", password="x" * 12, is_staff=True))
        self.client.force_login(self.user)
        import_groups(SAMPLE, "json")
        self.gold = ProductTier.objects.create(name="Gold")
        self.lev = LeverageOption.objects.create(value=200)

    def test_login_required(self):
        self.client.logout()
        r = self.client.get(reverse("group_mapping"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])

    def test_dashboard_shows_counts(self):
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "MT5 groups")
        self.assertEqual(r.context["stats"]["groups"], 4)
        self.assertEqual(r.context["stats"]["unmapped"], 4)
        self.assertEqual(r.context["stats"]["non_usd"], 1)

    def test_group_page_filters(self):
        r = self.client.get(reverse("group_mapping"), {"status": "with_accounts"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["total"], 2)
        r = self.client.get(reverse("group_mapping"), {"kind": "coverage"})
        self.assertEqual(r.context["total"], 1)
        r = self.client.get(reverse("group_mapping"), {"q": "10A90B"})
        self.assertEqual(r.context["total"], 1)

    def test_save_mapping_via_formset(self):
        r = self.client.get(reverse("group_mapping"), {"q": "STG-A"})
        formset = r.context["formset"]
        mapping = formset[0].instance
        data = {
            "form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "1", "form-MIN_NUM_FORMS": "0", "form-MAX_NUM_FORMS": "1000",
            "form-0-id": str(mapping.pk), "form-0-product": str(self.gold.pk), "form-0-kind": "live",
            "form-0-book": "A", "form-0-default_leverage": str(self.lev.pk), "form-0-open_for_new_accounts": "on",
            "form-0-notes": "saved in test",
        }
        r = self.client.post(reverse("group_mapping") + "?q=STG-A", data, follow=True)
        self.assertContains(r, "Saved 1 mapping change(s).")
        mapping.refresh_from_db()
        self.assertEqual(mapping.product, self.gold)
        self.assertEqual(mapping.default_leverage, self.lev)
        self.assertTrue(mapping.open_for_new_accounts)
        self.assertTrue(mapping.is_mapped)
        self.assertEqual(mapping.updated_by, self.user)

    def test_bulk_apply_to_filter(self):
        r = self.client.post(reverse("group_mapping") + "?q=real", {"bulk": "1", "bulk_book": "B", "bulk_kind": "live"}, follow=True)
        self.assertContains(r, "Applied to")
        real = GroupMapping.objects.filter(group__name__icontains="real")
        self.assertTrue(real.exists())
        self.assertTrue(all(m.book == "B" and m.kind == "live" for m in real))
        self.assertFalse(GroupMapping.objects.filter(group__name__icontains="demo", book="B").exists())
        r = self.client.post(reverse("group_mapping"), {"bulk": "1"}, follow=True)
        self.assertContains(r, "Choose at least one value")

    def test_settings_pages_render(self):
        for name in ("leverage_settings", "product_settings"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_import_button_reports_missing_json(self):
        with self.settings(MT5_GROUPS_JSON="C:/definitely/missing.json"):
            r = self.client.post(reverse("run_import"), {"source": "json"}, follow=True)
        self.assertContains(r, "Import failed")
