from io import StringIO
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from clients.models import Client
from ib.models import IBPlan, IBProfile, SymbolGroup


def make(name, email, parent=None, plan=None):
    u = get_user_model().objects.create_user(name, password="p" * 12, email=email)
    c = Client.objects.create(user=u, country="AE")
    plan = plan or IBPlan.objects.create(name=f"plan {name}", per_lot=Decimal("0"))
    return IBProfile.objects.create(client=c, code=IBProfile.new_code(), status="active", plan=plan, parent=parent)


class RemoveTestRecordsTests(TestCase):
    def setUp(self):
        self.rule = IBPlan.objects.create(name="TEST_RULE_MASTER", per_lot=Decimal("0"))
        SymbolGroup.objects.create(name="TEST_GROUP_01")
        self.master = make("tm", "test_master_01@example.invalid", plan=self.rule)
        self.sub = make("ts", "test_sub_01@example.invalid", parent=self.master, plan=self.rule)
        make("real", "someone@real.com")
        SymbolGroup.objects.create(name="Gold")

    def run_cmd(self, *args):
        out = StringIO()
        call_command("remove_test_records", *args, stdout=out)
        return out.getvalue()

    def test_without_yes_it_only_lists(self):
        text = self.run_cmd()
        self.assertIn("TEST_RULE_MASTER", text)
        self.assertEqual(get_user_model().objects.count(), 3)

    def test_with_yes_it_removes_only_the_test_records(self):
        self.run_cmd("--yes")
        self.assertEqual(list(get_user_model().objects.values_list("email", flat=True)), ["someone@real.com"])
        self.assertFalse(IBPlan.objects.filter(name="TEST_RULE_MASTER").exists())
        self.assertEqual(list(SymbolGroup.objects.values_list("name", flat=True)), ["Gold"])
        self.assertTrue(IBPlan.objects.filter(name="plan real").exists())


class RemoveNamedRulesTests(TestCase):
    def setUp(self):
        IBPlan.objects.create(name="TEST PLAN", per_lot=Decimal("0"))
        IBPlan.objects.create(name="test1", per_lot=Decimal("0"))
        self.real = IBPlan.objects.create(name="Gold partners", per_lot=Decimal("1"))
        self.in_use = IBPlan.objects.create(name="Old but used", per_lot=Decimal("1"))
        make("holder", "holder@real.com", plan=self.in_use)

    def run_cmd(self, *args):
        out = StringIO()
        call_command("remove_test_records", *args, stdout=out)
        return out.getvalue()

    def test_without_yes_it_lists_the_named_rules_and_how_many_ibs_are_on_them(self):
        text = self.run_cmd("--rule", "TEST PLAN", "--rule", "test1")
        self.assertIn("rule: TEST PLAN (0 IB(s) on it)", text)
        self.assertIn("rule: test1 (0 IB(s) on it)", text)
        self.assertEqual(IBPlan.objects.filter(name__in=["TEST PLAN", "test1"]).count(), 2)

    def test_with_yes_it_removes_only_the_rules_named_exactly(self):
        self.run_cmd("--yes", "--rule", "TEST PLAN", "--rule", "test1")
        self.assertEqual(sorted(IBPlan.objects.values_list("name", flat=True)), ["Gold partners", "Old but used"])

    def test_a_name_that_does_not_match_exactly_is_reported_and_nothing_else_is_touched(self):
        text = self.run_cmd("--yes", "--rule", "test")
        self.assertIn("rule not found", text)
        self.assertEqual(IBPlan.objects.count(), 4)

    def test_a_rule_that_still_has_an_ib_on_it_is_not_removed(self):
        text = self.run_cmd("--yes", "--rule", "TEST PLAN", "--rule", "Old but used")
        self.assertIn("Nothing was removed", text)
        self.assertEqual(IBPlan.objects.count(), 4)
