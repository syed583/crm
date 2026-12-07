"""Copy commission only on copied trades and collected on schedule; a PAMM manager cannot take investors' money."""

import time
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from clients.models import Client, Transaction
from clients.services import AccountRuleError, open_account, request_transaction, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import DealInfo, FakeManagerService, ManagerServiceError, _FAKE_ACCOUNTS, _FAKE_POSITIONS
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading import services as ts
from trading.copier import run_once
from trading.models import FeeSettlement, PammFund, Strategy
from trading.services import follow, invest, redeem, settle_fees, unfollow


class Base(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.leader = self.person("leader", 1000)
        self.other = self.person("other", 1000)

    def person(self, name, money):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        c.acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        staff_post_transaction(c.acc, "deposit", Decimal(money), method="bank", reference="", note="", actor=self.staff)
        return c


@override_settings(CRM_MT5_FAKE="1")
class CopyFeeTests(Base):
    def copied_trade(self, profit):
        svc = FakeManagerService()
        ticket = svc.open_position(self.leader.acc.login, "EURUSD", "buy", 1.0, "m")
        run_once(execute=True)
        _FAKE_POSITIONS[self.other.acc.login][-1].profit = profit
        svc.close_position(self.leader.acc.login, ticket, "m")
        run_once(execute=True)

    def setUp(self):
        super().setUp()
        self.s = Strategy.objects.create(client=self.leader, account=self.leader.acc, name="Alpha", status="active", performance_fee_pct=Decimal("20"))
        self.sub = follow(self.s, self.other, self.other.acc, mode="ratio", ratio=Decimal("1"), max_lot=Decimal("5"))

    def own_trade(self, profit):
        _FAKE_ACCOUNTS[self.other.acc.login]["deals"].append(DealInfo(ticket=9_900_001, time=int(time.time()), action=0, entry=1, symbol="XAUUSD",
                                                                       volume_lots=1.0, price=1, profit=profit, swap=0, commission=0, comment="mine", position_id=9_900_000))
        _FAKE_ACCOUNTS[self.other.acc.login]["balance"] += profit

    def test_own_trades_are_not_charged(self):
        self.copied_trade(50.0)
        self.own_trade(500.0)
        res = settle_fees(actor=self.staff)[0]
        self.assertEqual((res.net_profit, res.fee), (Decimal("50.00"), Decimal("10.00")))

    def test_collected_automatically_only_when_due_and_after_stopping(self):
        self.copied_trade(100.0)
        self.assertEqual(settle_fees(due_only=True), [])                       # started today: not due
        unfollow(self.sub, actor=self.staff)
        self.sub.started_at = timezone.now() - timezone.timedelta(days=8)
        self.sub.save(update_fields=["started_at"])
        call_command("run_jobs")
        st = FeeSettlement.objects.get()
        self.assertEqual((st.fee, st.ok), (Decimal("20.00"), True))             # stopping does not avoid the fee
        call_command("run_jobs")
        self.assertEqual(Transaction.objects.filter(reference=f"copy fee {self.s.pk}").count(), 1)

    def test_follower_is_not_charged_twice_when_paying_the_leader_fails(self):
        self.copied_trade(100.0)
        real = ts.staff_post_transaction

        def flaky(account, type_, amount, **kw):
            if account == self.leader.acc:
                raise ManagerServiceError("MT5 timeout")
            return real(account, type_, amount, **kw)

        with mock.patch.object(ts, "staff_post_transaction", side_effect=flaky):
            st = settle_fees(actor=self.staff)[0]
        self.assertIn("owner was not paid", st.error)
        settle_fees(actor=self.staff)
        self.assertEqual(Transaction.objects.filter(reference=f"copy fee {self.s.pk}", status="completed").count(), 1)


@override_settings(CRM_MT5_FAKE="1")
class PammProtectionTests(Base):
    def setUp(self):
        super().setUp()
        self.fund = PammFund.objects.create(manager=self.leader, master_account=self.leader.acc, name="Fund", status="open", performance_fee_pct=Decimal("20"))
        self.inv = invest(self.fund, self.other, self.other.acc, Decimal("500"))      # manager 1000 + investor 500

    def withdraw(self, amount):
        return request_transaction(self.leader, self.leader.acc, "withdrawal", Decimal(amount), method="bank", actor=self.leader.user)

    def test_manager_can_only_take_their_own_share(self):
        with self.assertRaises(AccountRuleError):
            self.withdraw("1000.01")
        with self.assertRaises(AccountRuleError):
            staff_post_transaction(self.leader.acc, "withdrawal", Decimal("1200"), method="bank", reference="", note="", actor=self.staff)
        self.assertFalse(Transaction.objects.filter(status="pending").exists())
        self.assertEqual(_FAKE_ACCOUNTS[self.leader.acc.login]["balance"], 1500.0)
        staff_post_transaction(self.leader.acc, "withdrawal", Decimal("600"), method="bank", reference="", note="", actor=self.staff)
        staff_post_transaction(self.leader.acc, "deposit", Decimal("300"), method="bank", reference="", note="", actor=self.staff)
        # the manager moving their own money does not change what the investor gets back
        paid = redeem(self.inv, actor=self.staff)
        self.assertEqual((paid.redeemed_amount, paid.redeemed_fee), (Decimal("500.00"), Decimal("0")))

    def test_profit_is_still_shared(self):
        _FAKE_ACCOUNTS[self.leader.acc.login]["balance"] = 1650.0                      # +10%
        with self.assertRaises(AccountRuleError):
            self.withdraw("1101")                                                       # own share is now 1100
        paid = redeem(self.inv, actor=self.staff)
        self.assertEqual((paid.redeemed_amount, paid.redeemed_fee), (Decimal("540.00"), Decimal("10.00")))
        # the fee landed in the fund account, so it is the manager's: 1650 - 550 + 10
        self.assertEqual(_FAKE_ACCOUNTS[self.leader.acc.login]["balance"], 1110.0)
        with self.assertRaises(AccountRuleError):
            self.withdraw("1110.01")
        self.withdraw("1109.99")

    def test_failed_payout_cannot_take_the_money_twice(self):
        real = ts.staff_post_transaction

        def flaky(account, type_, amount, **kw):
            if account == self.other.acc:
                raise ManagerServiceError("MT5 timeout")
            return real(account, type_, amount, **kw)

        with mock.patch.object(ts, "staff_post_transaction", side_effect=flaky), self.assertRaises(AccountRuleError):
            redeem(self.inv, actor=self.staff)
        self.inv.refresh_from_db()
        self.assertIn("post it by hand", self.inv.error)
        with self.assertRaises(AccountRuleError):
            redeem(self.inv, actor=self.staff)
        self.assertEqual(_FAKE_ACCOUNTS[self.leader.acc.login]["balance"], 1000.0)
