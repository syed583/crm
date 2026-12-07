"""CRM wallet: rewards arrive automatically, the client moves them to MT5, nothing is paid or spent twice."""

from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients import wallet
from clients.models import Client, Transaction, Wallet, WalletEntry
from clients.services import AccountRuleError, open_account, staff_post_transaction
from clients.tests import make_owner
from ib.models import IBCommission, IBPlan
from ib.services import apply_for_ib, approve_ib, attribute_referral, run_commissions
from mt5.importer import import_groups
from mt5.manager_service import FakeManagerService, ManagerServiceError, _FAKE_ACCOUNTS
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from promotions.models import BonusAward, BonusRule
from support.models import Ticket
from trading.models import Contest
from trading.services import join_contest, pay_prizes, refresh_contest


@override_settings(CRM_MT5_FAKE="1")
class WalletTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.c = self._client("walt")

    def _client(self, name):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        c.acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        return c

    def test_offer_partner_and_prize_land_in_the_wallet(self):
        # offer: matched on deposit, paid into the wallet without anyone clicking
        BonusRule.objects.create(name="Cash 10%", percent=10, mode="auto", form="bonus")
        staff_post_transaction(self.c.acc, "deposit", Decimal("500"), method="bank", reference="", note="", actor=self.staff)
        self.assertEqual((wallet.balance_of(self.c), BonusAward.objects.get().status), (Decimal("50.00"), "awarded"))
        self.assertEqual(_FAKE_ACCOUNTS[self.c.acc.login]["balance"], 500.0)            # not on MT5 yet
        # partner earnings: paid by the job into the partner's wallet, no payout account needed
        partner = self._client("iris")
        ib = approve_ib(apply_for_ib(partner), plan=IBPlan.objects.create(name="D", deposit_percent=Decimal("10")), payout_account=None, actor=self.staff)
        friend = self._client("finn")
        attribute_referral(friend, ib.code)
        staff_post_transaction(friend.acc, "deposit", Decimal("200"), method="bank", reference="", note="", actor=self.staff)
        run_commissions(days=2, payout=True)
        run_commissions(days=2, payout=True)
        self.assertEqual(wallet.balance_of(partner), Decimal("20.00") + Decimal("0"))
        self.assertEqual(IBCommission.objects.get().status, "paid")
        # competition prize
        contest = Contest.objects.create(name="Cup", starts_at=timezone.now() - timezone.timedelta(days=1), ends_at=timezone.now() + timezone.timedelta(days=1),
                                         status="open", prize_amounts="30", prize_form="bonus")
        join_contest(contest, self.c, self.c.acc)
        contest.ends_at = timezone.now() - timezone.timedelta(minutes=1)
        contest.save()
        refresh_contest(contest)
        self.assertEqual(pay_prizes(contest), [])
        self.assertEqual(wallet.balance_of(self.c), Decimal("80.00"))

    def test_move_to_mt5_once_and_never_more_than_held(self):
        wallet.credit(self.c, Decimal("100"), "bonus", reference="t:1")
        wallet.credit(self.c, Decimal("100"), "bonus", reference="t:1")                 # same reward again
        self.assertEqual(wallet.balance_of(self.c), Decimal("100.00"))
        with self.assertRaises(AccountRuleError):
            wallet.move_to_account(self.c, self.c.acc, Decimal("100.01"), actor=self.c.user)
        other = self._client("olga")
        with self.assertRaises(AccountRuleError):
            wallet.move_to_account(self.c, other.acc, Decimal("10"), actor=self.c.user)  # not their account
        self.client.force_login(self.c.user)
        r = self.client.post(reverse("client_wallet"), {"action": "move", "account_id": self.c.acc.pk, "amount": "60"}, follow=True)
        self.assertContains(r, "60.00 USD moved")
        self.assertEqual((wallet.balance_of(self.c), _FAKE_ACCOUNTS[self.c.acc.login]["balance"]), (Decimal("40.00"), 60.0))
        self.assertEqual(Transaction.objects.get(type="wallet_in").status, "completed")
        self.assertContains(self.client.post(reverse("client_wallet"), {"action": "move", "account_id": self.c.acc.pk, "amount": "nan"}, follow=True), "enter an amount")

    def test_failed_transfer_returns_the_money(self):
        wallet.credit(self.c, Decimal("50"), "bonus", reference="t:2")
        with mock.patch.object(FakeManagerService, "balance_operation", side_effect=ManagerServiceError("down")):
            with self.assertRaises(AccountRuleError):
                wallet.move_to_account(self.c, self.c.acc, Decimal("50"), actor=self.c.user)
        self.assertEqual(wallet.balance_of(self.c), Decimal("50.00"))
        self.assertEqual(sum(e.amount for e in WalletEntry.objects.filter(client=self.c)), Decimal("50.00"))
        # money moved but the follow-up reading failed: it is not returned a second time
        with mock.patch.object(FakeManagerService, "account_state", side_effect=ManagerServiceError("slow")):
            wallet.move_to_account(self.c, self.c.acc, Decimal("50"), actor=self.c.user)
        self.assertEqual((wallet.balance_of(self.c), _FAKE_ACCOUNTS[self.c.acc.login]["balance"]), (Decimal("0.00"), 50.0))

    def test_client_can_choose_mt5_instead(self):
        self.client.force_login(self.c.user)
        self.client.post(reverse("client_wallet"), {"action": "preference", "reward_to": "mt5"})
        self.c.refresh_from_db()
        BonusRule.objects.create(name="Cash 10%", percent=10, mode="auto", form="bonus")
        staff_post_transaction(self.c.acc, "deposit", Decimal("100"), method="bank", reference="", note="", actor=self.staff)
        self.assertEqual((wallet.balance_of(self.c), _FAKE_ACCOUNTS[self.c.acc.login]["balance"]), (Decimal("0"), 110.0))

    def test_admin_sees_wallets_and_waiting_support(self):
        wallet.credit(self.c, Decimal("5"), "bonus", reference="t:3")
        Ticket.objects.create(client=self.c, subject="Help")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_wallets")), "Walt")
        self.assertEqual(self.client.get(reverse("support_waiting")).json(), {"waiting": 1})
        self.client.force_login(self.c.user)
        self.assertNotEqual(self.client.get(reverse("staff_wallets")).status_code, 200)
        self.assertNotEqual(self.client.get(reverse("support_waiting")).status_code, 200)
        call_command("run_jobs")
