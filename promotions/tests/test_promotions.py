from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, Transaction
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption, ProductTier
from mt5.tests.test_importer import SAMPLE
from promotions.models import BonusAward, BonusRule


@override_settings(CRM_MT5_FAKE="1")
class BonusTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.gold = ProductTier.objects.create(name="Gold")
        lev = LeverageOption.objects.create(value=100)
        m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        m.product, m.kind, m.open_for_new_accounts = self.gold, "live", True
        m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("alice", password="p" * 12, first_name="Alice", email="a@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved", reward_to="mt5")
        self.acc, _ = open_account(self.c, m, lev, "live", actor=self.staff)

    def test_auto_bonus_on_deposit_once(self):
        BonusRule.objects.create(name="Welcome 30%", percent=30, min_deposit=100, max_bonus=500, mode="auto", form="credit")
        staff_post_transaction(self.acc, "deposit", Decimal("50"), method="bank", reference="", note="", actor=self.staff)
        self.assertEqual(BonusAward.objects.count(), 0)  # below minimum
        staff_post_transaction(self.acc, "deposit", Decimal("1000"), method="bank", reference="", note="", actor=self.staff)
        award = BonusAward.objects.get()
        self.assertEqual((award.amount, award.status), (Decimal("300.00"), "awarded"))
        self.assertEqual(award.bonus_transaction.type, Transaction.Type.CREDIT_IN)
        self.acc.refresh_from_db()
        self.assertEqual((self.acc.last_balance, self.acc.last_credit), (1050.0, 300.0))
        staff_post_transaction(self.acc, "deposit", Decimal("1000"), method="bank", reference="", note="", actor=self.staff)
        self.assertEqual(BonusAward.objects.count(), 1)  # once per client
        # staff awards list and client offers page
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("offer_awards")), "Welcome 30%")

    def test_claim_bonus_capped(self):
        BonusRule.objects.create(name="Claim me", percent=50, max_bonus=100, mode="claim", form="bonus", once_per_client=False)
        staff_post_transaction(self.acc, "deposit", Decimal("1000"), method="bank", reference="", note="", actor=self.staff)
        award = BonusAward.objects.get()
        self.assertEqual((award.amount, award.status), (Decimal("100.00"), "claimable"))
        self.client.login(username="alice", password="p" * 12)
        r = self.client.get(reverse("client_offers"))
        self.assertContains(r, "Claim")
        r = self.client.post(reverse("client_claim_offer", args=[award.pk]), follow=True)
        self.assertContains(r, "added to account")
        award.refresh_from_db()
        self.assertEqual((award.status, award.bonus_transaction.type), ("awarded", Transaction.Type.BONUS))
        r = self.client.post(reverse("client_claim_offer", args=[award.pk]), follow=True)
        self.assertContains(r, "already claimed")

    def test_kyc_required_and_product_filter(self):
        BonusRule.objects.create(name="Gold only", percent=10, product=self.gold, requires_kyc=True)
        self.c.kyc_status = "pending"
        self.c.save()
        staff_post_transaction(self.acc, "deposit", Decimal("100"), method="bank", reference="", note="", actor=self.staff)
        self.assertEqual(BonusAward.objects.count(), 0)
