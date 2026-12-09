"""The IB payouts page: who asked, who has money ready, pay from it, failed payouts made payable again, CSV."""

import time
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.services import open_account
from clients.tests import make_owner
from core.tests.test_access import PASSWORD, staff
from ib.models import IBCommission, IBPayout, IBPlan, IBProfile
from ib.services import assign_client, run_commissions
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo, ManagerServiceError
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class PayoutPageTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.owner = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))
        user = get_user_model().objects.create_user("ivy", password=PASSWORD, first_name="Ivy", email="ivy@x.io")
        self.ivy = Client.objects.create(user=user, country="AE", kyc_status="approved", reward_to="mt5")
        acc, _ = open_account(self.ivy, self.m, self.lev, "live", actor=self.owner)
        self.ib = IBProfile.objects.create(client=self.ivy, code="IVY1", status="active", payout_account=acc,
                                           plan=IBPlan.objects.create(name="P", per_lot=Decimal("4"), auto_payout=False))
        tom_user = get_user_model().objects.create_user("tom", password=PASSWORD, first_name="Tom", email="tom@x.io")
        tom = Client.objects.create(user=tom_user, country="AE", kyc_status="approved")
        tom_acc, _ = open_account(tom, self.m, self.lev, "live", actor=self.owner)
        assign_client(tom, self.ib, actor=self.owner, effective_from=timezone.now() - timezone.timedelta(days=3))
        _FAKE_ACCOUNTS[tom_acc.login]["deals"].append(DealInfo(ticket=900, time=int(time.time()) - 60, action=1, entry=1, symbol="EURUSD", volume_lots=2.5,
                                                               price=1, profit=0, swap=0, commission=0, comment=""))
        run_commissions(days=2, payout=False)                                    # 2.5 lots x 4 = 10.00 earned

    def test_lists_pay_and_history(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("staff_ib_payouts"))
        self.assertContains(page, "Money ready, nobody asked yet")
        self.assertContains(page, "IVY1")
        self.ib.payout_requested_at = timezone.now()
        self.ib.save()
        self.assertContains(self.client.get(reverse("staff_ib_payouts")), "Asked to be paid")
        r = self.client.post(reverse("staff_ib_payouts"), {"action": "pay", "ib": self.ib.pk}, follow=True)
        self.assertContains(r, "Paid 10.00")
        self.assertEqual(IBPayout.objects.get().ok, True)
        self.assertContains(self.client.get(reverse("staff_ib_payouts")), "paid")
        r = self.client.post(reverse("staff_ib_payouts"), {"action": "pay", "ib": self.ib.pk}, follow=True)
        self.assertContains(r, "Nothing is available")                           # never paid twice
        self.assertIn("IVY1", self.client.get(reverse("staff_ib_payouts") + "?csv=1").content.decode())

    def test_a_failed_payout_can_be_made_payable_again(self):
        self.client.force_login(self.owner)
        with mock.patch("ib.services.staff_post_transaction", side_effect=ManagerServiceError("MT5 is down")):
            r = self.client.post(reverse("staff_ib_payouts"), {"action": "pay", "ib": self.ib.pk}, follow=True)
        self.assertContains(r, "MT5 is down")
        failed = IBPayout.objects.get()
        self.assertFalse(failed.ok)
        self.assertEqual(self.ib.available_total(), Decimal("0"))              # held as failed, not paid and not lost
        self.assertContains(self.client.get(reverse("staff_ib_payouts") + "?show=failed"), "Make payable again")
        self.client.post(reverse("staff_ib_payouts"), {"action": "retry", "payout": failed.pk})
        self.assertEqual(self.ib.available_total(), Decimal("10.00"))
        self.assertContains(self.client.post(reverse("staff_ib_payouts"), {"action": "pay", "ib": self.ib.pk}, follow=True), "Paid 10.00")
        self.assertEqual(IBPayout.objects.filter(ok=True).count(), 1)

    def test_only_the_money_roles_see_it(self):
        self.client.force_login(staff("Support"))
        self.assertNotEqual(self.client.get(reverse("staff_ib_payouts")).status_code, 200)


class PendingPartnerCannotBePaidTests(TestCase):
    def test_a_partner_who_is_not_active_cannot_be_paid_and_the_button_is_off(self):
        owner = make_owner(get_user_model().objects.create_user("boss2", password=PASSWORD, is_staff=True))
        user = get_user_model().objects.create_user("wait", password=PASSWORD, first_name="Wait", email="w@x.io")
        ib = IBProfile.objects.create(client=Client.objects.create(user=user, country="AE"), code="WAIT1", status="pending")
        self.client.force_login(owner)
        page = self.client.get(reverse("staff_ib_detail", args=[ib.pk]))
        self.assertContains(page, "Only an active partner can be paid")
        r = self.client.post(reverse("staff_ib_detail", args=[ib.pk]), {"action": "payout"}, follow=True)
        self.assertContains(r, "Only an active partner can be paid.")
        self.assertEqual(IBPayout.objects.count(), 0)
