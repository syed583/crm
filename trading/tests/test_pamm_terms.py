"""PAMM lock-in, management fee and fund cap."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.services import AccountRuleError, open_account, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading.models import PammFund
from trading.services import invest, redeem


@override_settings(CRM_MT5_FAKE="1")
class PammTermsTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.mgr = self._client("manager", 1000)
        self.inv = self._client("investor", 1000)
        self.fund = PammFund.objects.create(manager=self.mgr, master_account=self.mgr.acc, name="Alpha", status="open",
                                            performance_fee_pct=Decimal("20"), management_fee_pct=Decimal("12"), min_investment=Decimal("100"),
                                            lockin_days=30, max_fund_equity=Decimal("1500"))

    def _client(self, name, deposit):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal(deposit), method="bank", reference="", note="", actor=self.staff)
        c.acc = acc
        return c

    def test_cap_lockin_and_management_fee(self):
        with self.assertRaises(AccountRuleError):
            invest(self.fund, self.inv, self.inv.acc, Decimal("600"))      # 1000 + 600 > cap 1500
        inv = invest(self.fund, self.inv, self.inv.acc, Decimal("400"))
        with self.assertRaises(AccountRuleError):
            redeem(inv, actor=self.inv.user)                                 # locked for 30 days
        inv.created_at = timezone.now() - timezone.timedelta(days=73)       # 0.2 of a year
        inv.save(update_fields=["created_at"])
        inv = redeem(inv, actor=self.inv.user)
        # no profit -> no performance fee; management fee 12% * 0.2 year * 400 = 9.60
        self.assertEqual((inv.redeemed_fee, inv.redeemed_amount), (Decimal("9.60"), Decimal("390.40")))

    def test_staff_can_edit_terms(self):
        self.client.force_login(self.staff)
        r = self.client.post(reverse("staff_pamm_fund", args=[self.fund.pk]), {"action": "terms", "fee": "25", "mgmt_fee": "2", "min_investment": "250",
                                                     "max_fund_equity": "0", "lockin_days": "7", "terms": "Monthly statements"}, follow=True)
        self.assertContains(r, "Terms saved")
        self.fund.refresh_from_db()
        self.assertEqual((self.fund.performance_fee_pct, self.fund.management_fee_pct, self.fund.min_investment, self.fund.lockin_days, self.fund.terms),
                         (Decimal("25"), Decimal("2"), Decimal("250"), 7, "Monthly statements"))
        self.client.force_login(self.inv.user)
        self.assertContains(self.client.get(reverse("client_pamm")), "Money stays at least 7 days")
