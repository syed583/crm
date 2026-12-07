"""Promo codes, welcome bonuses, credit release by traded lots, expiry and removal on withdrawal."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, Transaction
from clients.services import open_account, review_kyc, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from promotions.models import BonusAward, BonusRule
from promotions.services import check_bonus_conditions


@override_settings(CRM_MT5_FAKE="1")
class BonusRuleTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("carol", password="p" * 12, first_name="Carol", email="c@x.io")
        self.c = Client.objects.create(user=u, country="India", kyc_status="approved")
        self.acc, _ = open_account(self.c, self.m, self.lev, "live", actor=self.staff)

    def deposit(self, amount, code=""):
        tx = Transaction.objects.create(client=self.c, account=self.acc, type="deposit", amount=Decimal(amount), currency="USD",
                                        method="bank", promo_code=code, requested_by=self.c.user)
        from clients.services import execute_transaction
        return execute_transaction(tx, actor=self.staff)

    def test_promo_code_and_country_gate(self):
        BonusRule.objects.create(name="Code only", percent=50, code="VIP50", mode="auto", form="credit", once_per_client=False)
        BonusRule.objects.create(name="Not here", percent=10, countries="AE, Nigeria", mode="auto", form="credit", once_per_client=False)
        self.deposit("200")                     # no code, wrong country -> nothing
        self.assertEqual(BonusAward.objects.count(), 0)
        self.deposit("200", code="vip50")       # case-insensitive code
        award = BonusAward.objects.get()
        self.assertEqual((award.rule.name, award.amount), ("Code only", Decimal("100.00")))
        self.c.country = "AE"
        self.c.save()
        self.deposit("100")
        self.assertTrue(BonusAward.objects.filter(rule__name="Not here", amount=Decimal("10.00")).exists())

    def test_release_after_lots_and_expiry_removal(self):
        rule = BonusRule.objects.create(name="Tradeable 30%", percent=30, mode="auto", form="credit", lots_to_release=Decimal("1"), valid_days=30)
        self.deposit("1000")
        award = BonusAward.objects.get()
        self.assertEqual((award.amount, award.status, rule.required_lots(award.amount)), (Decimal("300.00"), "awarded", Decimal("3.00")))
        self.assertIsNotNone(award.expires_at)
        self.acc.refresh_from_db()
        self.assertEqual(self.acc.last_credit, 300.0)
        # 2 lots traded: not enough yet
        now = int(time.time())
        _FAKE_ACCOUNTS[self.acc.login]["deals"].append(DealInfo(ticket=9001, time=now, action=0, entry=1, symbol="EURUSD", volume_lots=2.0,
                                                                 price=1.1, profit=5, swap=0, commission=0, comment=""))
        r = check_bonus_conditions(actor=self.staff)
        award.refresh_from_db()
        self.assertEqual((r["released"], award.status, award.lots_traded), (0, "awarded", Decimal("2.00")))
        # one more lot: credit becomes balance
        _FAKE_ACCOUNTS[self.acc.login]["deals"].append(DealInfo(ticket=9002, time=now, action=1, entry=1, symbol="XAUUSD", volume_lots=1.0,
                                                                 price=2000, profit=-3, swap=0, commission=0, comment=""))
        r = check_bonus_conditions(actor=self.staff)
        award.refresh_from_db()
        self.assertEqual((r["released"], award.status), (1, "released"))
        self.acc.refresh_from_db()
        self.assertEqual((self.acc.last_credit, self.acc.last_balance), (0.0, 1300.0))
        # a second, expired award is removed
        rule2 = BonusRule.objects.create(name="Short", percent=10, mode="auto", form="credit", valid_days=1)
        self.deposit("100")
        a2 = BonusAward.objects.get(rule=rule2)
        a2.expires_at = timezone.now() - timezone.timedelta(hours=1)
        a2.save(update_fields=["expires_at"])
        r = check_bonus_conditions(actor=self.staff)
        a2.refresh_from_db()
        self.assertEqual((r["removed"], a2.status), (1, "removed"))
        self.acc.refresh_from_db()
        self.assertEqual(self.acc.last_credit, 0.0)

    def test_credit_removed_on_withdrawal(self):
        BonusRule.objects.create(name="Sticky", percent=20, mode="auto", form="credit", remove_on_withdrawal=True)
        self.deposit("500")
        self.acc.refresh_from_db()
        self.assertEqual(self.acc.last_credit, 100.0)
        staff_post_transaction(self.acc, "withdrawal", Decimal("50"), method="bank", reference="", note="", actor=self.staff)
        award = BonusAward.objects.get()
        self.acc.refresh_from_db()
        self.assertEqual((award.status, self.acc.last_credit, self.acc.last_balance), ("removed", 0.0, 450.0))

    def test_welcome_bonus_on_kyc_approval(self):
        BonusRule.objects.create(name="Welcome 25", kind="welcome", percent=0, fixed_amount=Decimal("25"), mode="auto", form="credit", requires_kyc=True)
        u = get_user_model().objects.create_user("dan", password="p" * 12, first_name="Dan", email="d@x.io")
        c = Client.objects.create(user=u, country="India", kyc_status="pending")
        review_kyc(c, approve=True, reviewer=self.staff)
        self.assertEqual(BonusAward.objects.count(), 0)      # approved, but no live account yet: nothing to credit
        live, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        c.kyc_status = "pending"
        c.save()
        review_kyc(c, approve=True, reviewer=self.staff)
        award = BonusAward.objects.get(client=c)
        self.assertEqual((award.amount, award.status, award.deposit, award.account), (Decimal("25"), "awarded", None, live))
        review_kyc(c, approve=True, reviewer=self.staff)     # approving again does not pay twice
        self.assertEqual(BonusAward.objects.filter(client=c).count(), 1)
        # offers page shows the terms; awards page lists the welcome award
        self.client.force_login(c.user)
        r = self.client.get(reverse("client_offers"))
        self.assertContains(r, "Welcome 25")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("offer_awards")), "welcome")

    def test_client_deposit_form_carries_promo_code(self):
        self.client.force_login(self.c.user)
        self.client.post(reverse("client_money"), {"account": self.acc.pk, "type": "deposit", "amount": "100", "method": "bank", "promo_code": " vip50 "})
        self.assertEqual(Transaction.objects.filter(status="pending").get().promo_code, "vip50")
