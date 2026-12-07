"""Review fixes: internal transfers do not count as client deposits or withdrawals; a half-done bonus release resumes safely."""

import time
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from clients.models import Client, Transaction
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from ib.models import IBCommission, IBPlan
from ib.services import apply_for_ib, approve_ib, attribute_referral
from mt5.importer import import_groups
from mt5.manager_service import ManagerServiceError, _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from promotions import services as promo
from promotions.models import BonusAward, BonusRule


@override_settings(CRM_MT5_FAKE="1")
class ReviewFixTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("eve", password="p" * 12, first_name="Eve", email="e@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.acc, _ = open_account(self.c, self.m, self.lev, "live", actor=self.staff)

    def test_internal_movements_do_not_touch_bonuses_or_ib(self):
        BonusRule.objects.create(name="Sticky 20", percent=20, mode="auto", form="credit", remove_on_withdrawal=True, once_per_client=False)
        # IB with CPA: the referred client's internal deposits must not count
        ib_user = get_user_model().objects.create_user("ibx", password="p" * 12, first_name="Ib")
        ib_client = Client.objects.create(user=ib_user, country="AE", kyc_status="approved")
        ib_acc, _ = open_account(ib_client, self.m, self.lev, "live", actor=self.staff)
        plan = IBPlan.objects.create(name="CPA", cpa_amount=Decimal("50"), cpa_min_deposit=Decimal("300"), deposit_percent=Decimal("10"))
        ib = approve_ib(apply_for_ib(ib_client), plan=plan, payout_account=ib_acc, actor=self.staff)
        attribute_referral(self.c, ib.code)
        # a real bank deposit: bonus credit and deposit share as expected
        staff_post_transaction(self.acc, "deposit", Decimal("500"), method="bank", reference="", note="", actor=self.staff)
        self.acc.refresh_from_db()
        self.assertEqual((self.acc.last_credit, BonusAward.objects.count(), IBCommission.objects.filter(kind="deposit").count()), (100.0, 1, 1))
        self.assertEqual(IBCommission.objects.filter(kind="cpa").count(), 1)          # 500 >= 300 from the bank deposit
        IBCommission.objects.filter(kind="cpa").delete()
        # internal transfers (PAMM / fees / corrections): no bonus, no commission, no credit removal
        staff_post_transaction(self.acc, "deposit", Decimal("1000"), method="internal", reference="PAMM 1 redemption", note="", actor=self.staff)
        self.assertEqual((BonusAward.objects.count(), IBCommission.objects.filter(kind="deposit").count(), IBCommission.objects.filter(kind="cpa").count()), (1, 1, 0))
        staff_post_transaction(self.acc, "withdrawal", Decimal("200"), method="internal", reference="PAMM 1 in", note="", actor=self.staff)
        self.acc.refresh_from_db()
        self.assertEqual((self.acc.last_credit, BonusAward.objects.get().status), (100.0, "awarded"))
        # a real withdrawal still removes the credit
        staff_post_transaction(self.acc, "withdrawal", Decimal("50"), method="bank", reference="", note="", actor=self.staff)
        self.acc.refresh_from_db()
        self.assertEqual((self.acc.last_credit, BonusAward.objects.get().status), (0.0, "removed"))

    def test_release_resumes_after_second_step_fails(self):
        BonusRule.objects.create(name="Tradeable", percent=10, mode="auto", form="credit", lots_to_release=Decimal("1"))
        staff_post_transaction(self.acc, "deposit", Decimal("1000"), method="bank", reference="", note="", actor=self.staff)
        award = BonusAward.objects.get()
        _FAKE_ACCOUNTS[self.acc.login]["deals"].append(DealInfo(ticket=5001, time=int(time.time()), action=0, entry=1, symbol="EURUSD", volume_lots=1.0,
                                                                 price=1, profit=0, swap=0, commission=0, comment=""))
        real_post = promo.staff_post_transaction

        def flaky(account, type_, amount, **kw):
            if type_ == Transaction.Type.BONUS:
                raise ManagerServiceError("MT5 timeout")
            return real_post(account, type_, amount, **kw)

        with mock.patch.object(promo, "staff_post_transaction", side_effect=flaky):
            r = promo.check_bonus_conditions(actor=self.staff)
        award.refresh_from_db()
        self.acc.refresh_from_db()
        self.assertEqual((r["released"], award.status, self.acc.last_credit, self.acc.last_balance), (0, "awarded", 0.0, 1000.0))
        self.assertIsNotNone(award.remove_tx)
        self.assertIn("MT5 timeout", award.error)
        # next run finishes the release without taking the credit again
        r = promo.check_bonus_conditions(actor=self.staff)
        award.refresh_from_db()
        self.acc.refresh_from_db()
        self.assertEqual((r["released"], award.status, self.acc.last_credit, self.acc.last_balance), (1, "released", 0.0, 1100.0))
        self.assertEqual(Transaction.objects.filter(type="credit_out", account=self.acc).count(), 1)
