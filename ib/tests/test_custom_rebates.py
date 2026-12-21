"""Rebate by exact symbol on a plan, and a custom rebate for one IB. Test data only."""

from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import AccountRuleError
from clients.tests import make_owner
from ib.models import ContractSize, IBPlan, IBPlanRate, IBProfile, plan_rate
from ib.services import set_custom_rebate
from mt5.importer import import_groups
from mt5.tests.test_importer import SAMPLE

D = Decimal


@override_settings(CRM_MT5_FAKE="1")
class CustomRebateTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        call_command("load_contract_sizes", stdout=StringIO())
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True))
        self.client.force_login(self.owner)
        self.plan = IBPlan.objects.create(name="Shared", per_lot=D("8"), markup_per_lot=D("12"), auto_payout=False)
        self.master = self.ib("master", self.plan, None)
        self.twin = self.ib("twin", self.plan, None)                    # another IB on the same shared plan
        self.sub = self.ib("sub", IBPlan.objects.create(name="Sub plan", per_lot=D("5"), auto_payout=False), self.master)

    def person(self, name):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        return Client.objects.create(user=u, country="AE", kyc_status="approved")

    def ib(self, name, plan, parent):
        return IBProfile.objects.create(client=self.person(name), code=IBProfile.new_code(), status="active", plan=plan, parent=parent, can_invite=True)

    def save_symbols(self, **rates):
        data = {"plan": self.plan.pk, "q": "XAUUSD"}
        for symbol, value in rates.items():
            data[f"rate|{symbol}"] = value
            data[f"old|{symbol}"] = ""
        return self.client.post(reverse("ib_symbol_rebates"), data, follow=True)

    # ---- by symbol, on a plan
    def test_the_page_lists_symbols_and_finds_them_by_name(self):
        r = self.client.get(reverse("ib_symbol_rebates"), {"plan": self.plan.pk, "q": "XAUUSD.c"})
        self.assertContains(r, "XAUUSD.c")
        self.assertContains(r, "XAUUSD.cnt")
        self.assertNotContains(r, "EURUSD.c<")

    def test_a_rebate_set_for_one_exact_symbol_does_not_touch_its_sibling(self):
        self.assertContains(self.save_symbols(**{"XAUUSD.c": "9.5"}), "1 symbol rebate(s) saved")
        self.plan.refresh_from_db()
        self.assertEqual(plan_rate(self.plan, "XAUUSD.c"), D("9.50"))
        self.assertEqual(plan_rate(self.plan, "XAUUSD.cnt"), D("8.00"))        # still the base rate
        self.assertEqual(plan_rate(self.plan, "XAUUSD"), D("8.00"))

    def test_an_untouched_row_changes_nothing_and_an_empty_box_removes_the_rate(self):
        IBPlanRate.objects.create(plan=self.plan, symbol_mask="XAUUSD.c", per_lot=D("9"))
        r = self.client.post(reverse("ib_symbol_rebates"), {"plan": self.plan.pk, "rate|XAUUSD.c": "9.00", "old|XAUUSD.c": "9.00"}, follow=True)
        self.assertContains(r, "Nothing was changed")
        self.client.post(reverse("ib_symbol_rebates"), {"plan": self.plan.pk, "rate|XAUUSD.c": "", "old|XAUUSD.c": "9.00"}, follow=True)
        self.assertFalse(self.plan.rates.filter(symbol_mask="XAUUSD.c").exists())

    def test_a_symbol_rebate_above_the_markup_is_blocked(self):
        self.assertContains(self.save_symbols(**{"XAUUSD.c": "13"}), "Not saved")       # the markup is 12
        self.assertFalse(self.plan.rates.exists())
        self.assertContains(self.save_symbols(**{"XAUUSD.c": "12"}), "saved")           # equal is allowed

    def test_a_symbol_rebate_that_is_not_an_amount_is_refused(self):
        self.assertContains(self.save_symbols(**{"XAUUSD.c": "lots"}), "not amounts")
        self.assertFalse(self.plan.rates.exists())

    def test_a_symbol_rate_above_a_sub_ibs_rate_cannot_be_given_to_the_parent_lower_than_the_sub(self):
        IBPlanRate.objects.create(plan=self.sub.plan, symbol_mask="XAUUSD.c", per_lot=D("6"))         # the sub-IB gets 6 on gold
        self.assertContains(self.save_symbols(**{"XAUUSD.c": "5"}), "Not saved")                        # the parent would get 5, below its sub-IB

    # ---- custom for one IB
    def test_a_custom_rebate_gives_the_ib_a_private_plan_and_leaves_the_shared_one_alone(self):
        set_custom_rebate(self.master, base=D("9"), overrides={"XAUUSD.c": D("11")}, actor=self.owner)
        self.master.refresh_from_db()
        self.assertEqual(self.master.plan.owner_ib_id, self.master.pk)
        self.assertEqual((plan_rate(self.master.plan, "EURUSD"), plan_rate(self.master.plan, "XAUUSD.c")), (D("9.00"), D("11.00")))
        self.plan.refresh_from_db()
        self.twin.refresh_from_db()
        self.assertEqual(self.twin.plan_id, self.plan.pk)
        self.assertEqual((self.plan.per_lot, self.plan.rates.count()), (D("8.00"), 0))                  # the shared plan is untouched

    def test_a_custom_rebate_can_be_changed_and_removed(self):
        set_custom_rebate(self.twin, base=None, overrides={"XAUUSD.c": D("10"), "XAG*": D("7")}, actor=self.owner)
        self.twin.refresh_from_db()
        set_custom_rebate(self.twin, base=None, overrides={"XAUUSD.c": D("10.5")}, actor=self.owner)    # XAG* left out: removed
        self.assertEqual(sorted((r.symbol_mask, r.per_lot) for r in self.twin.plan.rates.all()), [("XAUUSD.C", D("10.50"))])

    def test_a_custom_rebate_for_a_sub_ib_cannot_be_above_the_parent(self):
        with self.assertRaises(AccountRuleError):
            set_custom_rebate(self.sub, base=D("9"), overrides={}, actor=self.owner)                    # the parent gets 8
        with self.assertRaises(AccountRuleError):
            set_custom_rebate(self.sub, base=None, overrides={"XAUUSD.c": D("8.5")}, actor=self.owner)  # one symbol above the parent's 8
        self.sub.refresh_from_db()
        self.assertEqual(plan_rate(self.sub.plan, "XAUUSD.c"), D("5.00"))
        set_custom_rebate(self.sub, base=D("8"), overrides={"XAUUSD.c": D("8")}, actor=self.owner)      # equal to the parent: allowed
        self.sub.refresh_from_db()
        self.assertEqual(plan_rate(self.sub.plan, "XAUUSD.c"), D("8.00"))

    def test_a_custom_rebate_for_a_top_ib_cannot_be_above_the_markup(self):
        with self.assertRaises(AccountRuleError):
            set_custom_rebate(self.master, base=None, overrides={"XAUUSD.c": D("12.5")}, actor=self.owner)
        self.master.refresh_from_db()
        self.assertEqual(self.master.plan_id, self.plan.pk)                                              # nothing was created or switched

    def test_bad_names_are_refused(self):
        with self.assertRaises(AccountRuleError):
            set_custom_rebate(self.twin, base=None, overrides={"XAU USD; drop": D("1")}, actor=self.owner)

    def test_the_staff_page_saves_a_custom_rebate_and_shows_it(self):
        url = reverse("staff_ib_detail", args=[self.twin.pk])
        r = self.client.post(url, {"action": "custom_rebate", "custom_base": "8", "ov_total": "2", "ov_symbol_0": "XAUUSD.c", "ov_rate_0": "10",
                                   "ov_symbol_1": "", "ov_rate_1": ""}, follow=True)
        self.assertContains(r, "Custom rebate saved")
        self.assertContains(r, "XAUUSD.c")
        self.twin.refresh_from_db()
        self.assertEqual(plan_rate(self.twin.plan, "XAUUSD.c"), D("10.00"))
        r = self.client.post(url, {"action": "custom_rebate", "custom_base": "13", "ov_total": "0"}, follow=True)      # above the markup of 12
        self.assertContains(r, "Not saved")

    def test_partners_and_clients_cannot_open_the_symbol_page(self):
        self.client.force_login(self.master.client.user)
        self.assertNotEqual(self.client.get(reverse("ib_symbol_rebates")).status_code, 200)


@override_settings(CRM_MT5_FAKE="1")
class SymbolPageTests(CustomRebateTests):
    """The symbol page for one IB, the load button, and the MT5 group card being gone."""

    def test_the_symbol_list_can_be_loaded_with_one_press_and_the_page_then_lists_it(self):
        from ib.models import ContractSize
        ContractSize.objects.all().delete()
        r = self.client.get(reverse("ib_symbols", args=[self.twin.pk]))
        self.assertContains(r, "Load the symbol list")
        r = self.client.post(reverse("ib_symbols", args=[self.twin.pk]), {"action": "load_symbols"}, follow=True)
        self.assertContains(r, "symbol list is loaded")
        self.assertEqual(ContractSize.objects.count(), 2392)
        self.assertContains(self.client.get(reverse("ib_symbols", args=[self.twin.pk]), {"q": "XAUUSD.cnt"}), "XAUUSD.cnt")

    def test_a_rebate_set_on_the_ib_symbol_page_is_for_that_ib_only(self):
        url = reverse("ib_symbols", args=[self.twin.pk])
        r = self.client.post(url, {"rate|XAUUSD.c": "10", "old|XAUUSD.c": "", "q": "XAUUSD"}, follow=True)
        self.assertContains(r, "1 symbol rebate(s) saved")
        self.twin.refresh_from_db()
        self.master.refresh_from_db()
        self.assertEqual(plan_rate(self.twin.plan, "XAUUSD.c"), D("10.00"))
        self.assertEqual(plan_rate(self.master.plan, "XAUUSD.c"), D("8.00"))                 # the other IB on the shared plan is unchanged
        r = self.client.post(url, {"rate|XAUUSD.c": "", "old|XAUUSD.c": "10.00"}, follow=True)         # emptied: removed
        self.twin.refresh_from_db()
        self.assertEqual(plan_rate(self.twin.plan, "XAUUSD.c"), D("8.00"))

    def test_the_ib_symbol_page_refuses_a_rate_above_the_parent(self):
        r = self.client.post(reverse("ib_symbols", args=[self.sub.pk]), {"rate|XAUUSD.c": "9", "old|XAUUSD.c": ""}, follow=True)
        self.assertContains(r, "cannot be above")
        self.sub.refresh_from_db()
        self.assertEqual(plan_rate(self.sub.plan, "XAUUSD.c"), D("5.00"))

    def test_the_ib_page_has_the_symbol_button_and_no_group_creation(self):
        r = self.client.get(reverse("staff_ib_detail", args=[self.twin.pk]))
        self.assertContains(r, "Pick symbols from the list")
        self.assertContains(r, "set on the MT5 server by your team")
        self.assertNotContains(r, "Create the group on MT5")
