"""A plan reads as a rebate plan; the share of deposits shows only when the plan pays one."""

from decimal import Decimal

from django.test import TestCase

from ib.models import IBPlan


class PlanLabelTests(TestCase):
    def test_label(self):
        plain = IBPlan.objects.create(name="TEST PLAN", per_lot=Decimal("5.00"))
        self.assertEqual(str(plain), "TEST PLAN - rebate 5.00 USD per lot")
        both = IBPlan.objects.create(name="Gold partners", per_lot=Decimal("7.00"), deposit_percent=Decimal("2.00"))
        self.assertEqual(str(both), "Gold partners - rebate 7.00 USD per lot + 2.00% of deposits")
