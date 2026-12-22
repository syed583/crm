from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client
from clients.tests import make_owner
from ib.models import IBPlan, IBProfile
from mt5.models import GroupMapping, MT5Group, ProductTier


@override_settings(CRM_MT5_FAKE="1")
class AutoAccountsTests(TestCase):
    def setUp(self):
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True)))
        self.p1 = ProductTier.objects.create(name="10 x Account", description="Trade bigger", spread_label="STANDARD", min_deposit=100, features="Trade your own account\nUp to $2M")
        self.p2 = ProductTier.objects.create(name="Raw Spread")
        self.m1 = self.mapping("real\\SC\\A", self.p1, "live", True)
        self.m2 = self.mapping("demo\\SC\\B", self.p2, "demo", False)
        self.free = self.mapping("real\\SC\\FREE", None, "unassigned", False)

    def mapping(self, name, product, kind, on):
        return GroupMapping.objects.create(group=MT5Group.objects.create(name=name, currency="USD", present_in_last_import=True), product=product, kind=kind, open_for_new_accounts=on)

    def ib(self, name):
        user = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), last_name="P", email=f"{name}@x.io")
        return IBProfile.objects.create(client=Client.objects.create(user=user, country="India"), code=IBProfile.new_code(), status="active",
                                        plan=IBPlan.objects.create(name="r" + name, per_lot=0, auto_payout=False))

    def test_cards_show_product_group_spread_ticks_and_state_and_filters_work(self):
        page = self.client.get(reverse("auto_accounts"))
        for text in ("10 x Account", "Trade bigger", "real\\SC\\A", "STANDARD", "Trade your own account", "Raw Spread", "Everyone", "Enabled", "Disabled", "LIVE", "DEMO"):
            self.assertContains(page, text)
        self.assertNotContains(page, 'data-edit="%d"' % self.free.pk)                     # an unmapped group is not a card
        self.assertEqual([m.pk for m in self.client.get(reverse("auto_accounts") + "?state=off").context["cards"]], [self.m2.pk])
        self.assertEqual([m.pk for m in self.client.get(reverse("auto_accounts") + "?kind=live").context["cards"]], [self.m1.pk])
        self.assertEqual([m.pk for m in self.client.get(reverse("auto_accounts") + "?q=raw").context["cards"]], [self.m2.pk])

    def test_toggle_flips_open_for_new_accounts_and_logs(self):
        r = self.client.post(reverse("auto_accounts"), {"action": "toggle", "mapping": self.m1.pk, "next": reverse("auto_accounts") + "?kind=live"}, follow=True)
        self.m1.refresh_from_db()
        self.assertFalse(self.m1.open_for_new_accounts)
        self.assertEqual(r.redirect_chain[-1][0], reverse("auto_accounts") + "?kind=live")
        self.assertTrue(AuditLog.objects.filter(action="auto_account_toggled").exists())

    def test_edit_saves_product_enabled_and_the_assigned_ibs(self):
        a, b = self.ib("aaa"), self.ib("bbb")
        self.client.post(reverse("auto_accounts"), {"action": "save", "mapping": self.m2.pk, "product": self.p1.pk, "enabled": "on", "book": "B", "ibs": [a.pk, b.pk]})
        self.m2.refresh_from_db()
        self.assertEqual((self.m2.product_id, self.m2.open_for_new_accounts, self.m2.book), (self.p1.pk, True, "B"))
        self.assertEqual(set(a.account_types.values_list("pk", flat=True)), {self.m2.pk})
        page = self.client.get(reverse("auto_accounts"))
        self.assertContains(page, "Aaa P, Bbb P")
        self.client.post(reverse("auto_accounts"), {"action": "save", "mapping": self.m2.pk, "product": self.p1.pk, "ibs": [b.pk]})
        self.assertEqual(a.account_types.count(), 0)
        self.assertEqual(b.account_types.count(), 1)
        self.m2.refresh_from_db()
        self.assertFalse(self.m2.open_for_new_accounts)                                   # the box was not ticked
        self.assertTrue(AuditLog.objects.filter(action="auto_account_changed").exists())

    def test_add_turns_a_free_group_into_a_card_and_checks_the_input(self):
        self.client.post(reverse("auto_accounts"), {"action": "add", "mapping": self.free.pk, "product": self.p2.pk, "kind": "live", "enabled": "on"})
        self.free.refresh_from_db()
        self.assertEqual((self.free.product_id, self.free.kind, self.free.open_for_new_accounts), (self.p2.pk, "live", True))
        self.assertContains(self.client.post(reverse("auto_accounts"), {"action": "add", "mapping": self.m1.pk, "kind": "live"}, follow=True), "Choose the MT5 group")

    def test_only_money_roles_may_use_it(self):
        sales = get_user_model().objects.create_user("sales1", password="p" * 12, is_staff=True)
        sales.groups.add(Group.objects.get_or_create(name="Sales")[0])
        self.client.force_login(sales)
        self.assertNotEqual(self.client.get(reverse("auto_accounts")).status_code, 200)
        self.client.post(reverse("auto_accounts"), {"action": "toggle", "mapping": self.m1.pk})
        self.m1.refresh_from_db()
        self.assertTrue(self.m1.open_for_new_accounts)

    def test_add_can_make_the_new_product_and_the_account_type_in_one_go(self):
        r = self.client.post(reverse("auto_accounts"), {"action": "add", "mapping": self.free.pk, "product": "new", "new_name": "5 x Pro", "new_description": "Bigger",
                                                        "new_spread": "RAW", "new_min_deposit": "250", "new_features": "Tick one\nTick two", "kind": "live", "enabled": "on"}, follow=True)
        p = ProductTier.objects.get(name="5 x Pro")
        self.assertEqual((p.spread_label, int(p.min_deposit), p.feature_list), ("RAW", 250, ["Tick one", "Tick two"]))
        self.free.refresh_from_db()
        self.assertEqual((self.free.product_id, self.free.kind, self.free.open_for_new_accounts), (p.pk, "live", True))
        self.assertContains(r, "5 x Pro")
        self.assertTrue(AuditLog.objects.filter(action="product_created").exists())

    def test_a_new_product_needs_a_name_and_cannot_repeat_one(self):
        before = ProductTier.objects.count()
        self.assertContains(self.client.post(reverse("auto_accounts"), {"action": "add", "mapping": self.free.pk, "product": "new", "new_name": " ", "kind": "live"}, follow=True), "Write the name")
        self.assertContains(self.client.post(reverse("auto_accounts"), {"action": "add", "mapping": self.free.pk, "product": "new", "new_name": "raw spread", "kind": "live"}, follow=True), "already exists")
        self.assertEqual(ProductTier.objects.count(), before)
        self.free.refresh_from_db()
        self.assertIsNone(self.free.product_id)

    def test_the_ib_list_has_the_add_account_type_popup_that_posts_to_the_same_place(self):
        page = self.client.get(reverse("staff_ibs"))
        for text in ("+ Account type", 'id="add-acc"', "+ A new product", "real\\SC\\FREE"):
            self.assertContains(page, text)
        self.assertContains(page, f'action="{reverse("auto_accounts")}"')
