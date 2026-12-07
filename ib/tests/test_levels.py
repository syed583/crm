"""Multi-level IB shares, CPA, per-symbol lot rates, minimum payout and payout requests."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from ib.models import IBCommission, IBPlan, IBPlanRate, IBProfile
from ib.services import approve_ib, apply_for_ib, attribute_referral, run_commissions
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class IBLevelTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.plan = IBPlan.objects.create(name="Master", per_lot=Decimal("5"), deposit_percent=Decimal("10"), cpa_amount=Decimal("50"),
                                          cpa_min_deposit=Decimal("300"), level2_percent=Decimal("20"), level3_percent=Decimal("5"), min_payout=Decimal("1000"))
        IBPlanRate.objects.create(plan=self.plan, symbol_mask="XAU*", per_lot=Decimal("10"))
        IBPlanRate.objects.create(plan=self.plan, symbol_mask="*JPY", per_lot=Decimal("3"))
        # top IB -> sub IB -> trader
        self.top = self._ib("top", code_from=None)
        self.sub = self._ib("sub", code_from=self.top)
        self.trader = self._client("trader", ref=self.sub)
        self.trader_acc, _ = open_account(self.trader, self.m, self.lev, "live", actor=self.staff)

    def _client(self, name, ref=None):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        if ref is not None:
            attribute_referral(c, ref.code)
        return c

    def _ib(self, name, code_from):
        c = self._client(name, ref=code_from)
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        ib = apply_for_ib(c)
        approve_ib(ib, plan=self.plan, payout_account=acc, actor=self.staff)
        return ib

    def test_symbol_rates_and_level_shares_and_cpa(self):
        # deposits: 10% to the sub IB, 20% of that to the top IB; CPA once deposits reach 300
        staff_post_transaction(self.trader_acc, "deposit", Decimal("200"), method="bank", reference="", note="", actor=self.staff)
        self.assertEqual(IBCommission.objects.filter(kind="cpa").count(), 0)
        staff_post_transaction(self.trader_acc, "deposit", Decimal("200"), method="bank", reference="", note="", actor=self.staff)
        dep = IBCommission.objects.filter(kind="deposit", ib=self.sub)
        self.assertEqual(sum(c.amount for c in dep), Decimal("40.00"))
        over = IBCommission.objects.filter(kind="override", ib=self.top, level=2)
        self.assertEqual(sum(c.amount for c in over), Decimal("8.00") + Decimal("10.00"))   # 20% of 40 deposit share + 20% of 50 CPA
        cpa = IBCommission.objects.get(kind="cpa")
        self.assertEqual((cpa.ib, cpa.amount), (self.sub, Decimal("50.00")))
        staff_post_transaction(self.trader_acc, "deposit", Decimal("100"), method="bank", reference="", note="", actor=self.staff)
        self.assertEqual(IBCommission.objects.filter(kind="cpa").count(), 1)                 # CPA only once
        # lots: gold uses the XAU* rate, yen the *JPY rate, the rest the plan rate
        now = int(time.time())
        deals = _FAKE_ACCOUNTS[self.trader_acc.login]["deals"]
        deals.append(DealInfo(ticket=1, time=now, action=0, entry=1, symbol="XAUUSD", volume_lots=1.0, price=1, profit=0, swap=0, commission=0, comment=""))
        deals.append(DealInfo(ticket=2, time=now, action=0, entry=1, symbol="USDJPY", volume_lots=2.0, price=1, profit=0, swap=0, commission=0, comment=""))
        deals.append(DealInfo(ticket=3, time=now, action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=1, profit=0, swap=0, commission=0, comment=""))
        res = run_commissions(days=2, payout=True, actor=self.staff)
        self.assertEqual(res["commissions"], 3)
        lot = {c.symbol: c.amount for c in IBCommission.objects.filter(kind="lot", ib=self.sub)}
        self.assertEqual(lot, {"XAUUSD": Decimal("10.00"), "USDJPY": Decimal("6.00"), "EURUSD": Decimal("5.00")})
        self.assertEqual(sum(c.amount for c in IBCommission.objects.filter(kind="override", ib=self.top, symbol="XAUUSD")), Decimal("2.00"))
        # minimum payout 1000 not reached: nothing paid automatically
        self.assertEqual(self.sub.payouts.count(), 0)
        self.assertTrue(any("below minimum" in m for _, m in res["payouts"]))
        # the partner asks for a payout: the next job pays regardless of the minimum
        self.client.force_login(self.sub.client.user)
        r = self.client.post(reverse("client_partner"), {"action": "request_payout"}, follow=True)
        self.assertContains(r, "Payout requested")
        res = run_commissions(days=2, payout=True, actor=self.staff)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.payouts.filter(ok=True).count(), 1)
        self.assertIsNone(self.sub.payout_requested_at)
        # partner page shows the plan terms and the network with levels
        r = self.client.get(reverse("client_partner"))
        self.assertContains(r, "XAU*")
        self.assertContains(r, "Per funded client")
        self.client.force_login(self.top.client.user)
        r = self.client.get(reverse("client_partner"))
        self.assertContains(r, "Level 2")
        self.assertContains(r, "Sub-partners")

    def test_owner_plan_editor_saves_rates(self):
        self.client.force_login(self.staff)
        r = self.client.get(reverse("ib_plans"))
        self.assertContains(r, "Per-symbol lot rates")
        self.assertContains(r, "XAU*")
