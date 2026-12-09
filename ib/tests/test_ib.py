import tempfile
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, Transaction
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from ib.models import IBCommission, IBPlan, IBProfile
from ib.services import approve_ib, attribute_referral, pay_out, run_commissions
from mt5.importer import import_groups
from mt5.manager_service import FakeManagerService, _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1", MEDIA_ROOT=tempfile.mkdtemp())
class IBTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        U = get_user_model()
        self.ib_client = Client.objects.create(user=U.objects.create_user("ibuser", password="p" * 12, first_name="Ivan"), country="AE", kyc_status="approved", reward_to="mt5")
        self.ib_acc, _ = open_account(self.ib_client, self.m, self.lev, "live", actor=self.staff)
        self.plan = IBPlan.objects.create(name="Standard", per_lot=Decimal("5"), deposit_percent=Decimal("10"))

    def test_apply_approve_refer_commission_payout(self):
        self.client.login(username="ibuser", password="p" * 12)
        from django.core.files.uploadedfile import SimpleUploadedFile
        r = self.client.post(reverse("partner_home"), {"website": "t.me/ivan", "previous_broker": "Old Broker", "trading_years": "3", "ib_since": "2022-05", "monthly_lots": "40",
                             "proof": SimpleUploadedFile("clients.png", b"\x89PNG\r\n\x1a\nproof", content_type="image/png")}, follow=True)
        self.assertContains(r, "Application received")
        ib = IBProfile.objects.get(client=self.ib_client)
        self.assertEqual(ib.status, "pending")
        approve_ib(ib, plan=self.plan, payout_account=self.ib_acc, actor=self.staff)
        # a new client registers with the code
        r = self.client.get(reverse("register") + f"?ref={ib.code}")
        self.client.logout()
        self.client.post(reverse("register"), {"first_name": "Ref", "last_name": "One", "email": "ref1@x.io", "referral_code": ib.code,
                                               "dial_code": "+91", "phone": "9811111111", "country": "India", "date_of_birth": "1992-02-02", "accept_terms": "on",
                                               "password1": "Very-strong-pass-123", "password2": "Very-strong-pass-123"})
        referred = Client.objects.get(user__email="ref1@x.io")
        self.assertEqual(referred.referred_by, ib)
        referred.kyc_status = "approved"
        referred.save()
        acc, _ = open_account(referred, self.m, self.lev, "live", actor=self.staff)
        # deposit share
        staff_post_transaction(acc, "deposit", Decimal("500"), method="bank", reference="", note="", actor=self.staff)
        c = IBCommission.objects.get(kind="deposit")
        self.assertEqual((c.amount, c.status), (Decimal("50.00"), "pending"))
        # a closed trade on the fake backend -> per-lot commission
        _FAKE_ACCOUNTS[acc.login]["deals"].append(DealInfo(ticket=777, time=int(__import__("time").time()), action=0, entry=1, symbol="EURUSD",
                                                          volume_lots=2.5, price=1.1, profit=10, swap=0, commission=0, comment=""))
        res = run_commissions(days=2, payout=True, actor=self.staff)
        self.assertEqual(res["commissions"], 1)
        lot = IBCommission.objects.get(kind="lot")
        self.assertEqual((lot.lots, lot.amount, lot.status), (Decimal("2.5000"), Decimal("12.50"), "paid"))
        c.refresh_from_db()
        self.assertEqual(c.status, "paid")
        payout = ib.payouts.get()
        self.assertTrue(payout.ok)
        self.assertEqual((payout.amount, payout.transaction.type), (Decimal("62.50"), Transaction.Type.IB_COMMISSION))
        self.ib_acc.refresh_from_db()
        self.assertEqual(self.ib_acc.last_balance, 62.5)
        # running again does not double count
        res = run_commissions(days=2, payout=True, actor=self.staff)
        self.assertEqual(res["commissions"], 0)
        self.assertEqual(ib.payouts.count(), 1)
        # staff pages
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_ibs")), ib.code)
        self.assertContains(self.client.get(reverse("staff_ib_detail", args=[ib.pk])), "Ref One")
        # partner page for the IB
        self.client.logout(); self.client.login(username="ibuser", password="p" * 12)
        r = self.client.get(reverse("partner_home"))
        self.assertContains(r, ib.code)
        self.assertContains(r, "62.50")

    def test_self_referral_ignored_and_profile_page(self):
        ib = IBProfile.objects.create(client=self.ib_client, code="SELF1234", status="active", plan=self.plan)
        self.assertIsNone(attribute_referral(self.ib_client, "SELF1234"))
        self.client.login(username="ibuser", password="p" * 12)
        r = self.client.post(reverse("client_profile"), {"first_name": "Ivan", "last_name": "P", "phone": "+9715", "language": "ru",
                                                         "national_currency": "aed", "preferred_channel": "whatsapp", "consent_whatsapp": "on"}, follow=True)
        self.assertContains(r, "Profile saved")
        self.ib_client.refresh_from_db()
        self.assertEqual((self.ib_client.national_currency, self.ib_client.preferred_channel, self.ib_client.consent_whatsapp), ("AED", "whatsapp", True))
