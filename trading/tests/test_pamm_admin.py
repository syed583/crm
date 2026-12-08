"""Admin creates a fund and works with investors; investors see value and take money out; a half-done investment is returned."""

from decimal import Decimal
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from mt5.manager_service import ManagerServiceError, _FAKE_ACCOUNTS
from trading import services as ts
from trading.models import PammFund, PammInvestment
from trading.services import invest
from clients.services import AccountRuleError
from trading.tests.test_fee_safety import Base


@override_settings(CRM_MT5_FAKE="1")
class PammAdminTests(Base):
    def create(self, **extra):
        self.client.force_login(self.staff)
        data = {"action": "create", "name": "Gold Growth", "manager": self.leader.pk, "account": self.leader.acc.pk, "fee": "20", "min_investment": "100", **extra}
        return self.client.post(reverse("staff_pamm"), data, follow=True)

    def test_create_invest_pay_out(self):
        self.create()
        fund = PammFund.objects.get()
        self.assertEqual((fund.status, fund.master_account), ("open", self.leader.acc))
        url = reverse("staff_pamm_fund", args=[fund.pk])
        self.client.post(url, {"action": "add", "account": self.other.acc.pk, "amount": "500"})
        inv = PammInvestment.objects.get()
        self.assertEqual(_FAKE_ACCOUNTS[self.other.acc.login]["balance"], 500.0)
        _FAKE_ACCOUNTS[self.leader.acc.login]["balance"] = 1650.0       # +10%
        PammFund.objects.update(nav_updated=None)
        page = self.client.get(url)
        for text in ("550.00", "10.00%", "1100.00"):
            self.assertContains(page, text.replace("1100.00", "1,100.00"))
        self.client.force_login(self.other.user)
        self.assertContains(self.client.get(reverse("client_pamm")), "Take money out")
        self.client.force_login(self.staff)
        self.client.post(url, {"action": "payout", "investment": inv.pk})
        self.assertEqual(_FAKE_ACCOUNTS[self.other.acc.login]["balance"], 1040.0)     # 500 + 550 - 10 fee

    def test_new_account_for_the_manager_and_wrong_choices(self):
        r = self.create(account=self.other.acc.pk)
        self.assertContains(r, "manager&#x27;s own live accounts")
        r = self.create(fee="150")
        self.assertContains(r, "between 0 and 100")
        self.assertFalse(PammFund.objects.exists())
        r = self.create(account="new", mapping=self.m.pk, leverage=self.lev.pk)
        fund = PammFund.objects.get()
        self.assertNotEqual(fund.master_account, self.leader.acc)
        self.assertContains(r, "Login for the manager, shown once")
        self.assertNotContains(self.client.get(reverse("staff_pamm_fund", args=[fund.pk])), "shown once")

    def test_half_done_investment_is_returned(self):
        self.create()
        fund = PammFund.objects.get()
        real = ts.staff_post_transaction

        def flaky(account, type_, amount, **kw):
            if account == self.leader.acc:
                raise ManagerServiceError("MT5 timeout")
            return real(account, type_, amount, **kw)

        with mock.patch.object(ts, "staff_post_transaction", side_effect=flaky), self.assertRaisesMessage(AccountRuleError, "was returned"):
            invest(fund, self.other, self.other.acc, Decimal("300"))
        self.assertEqual(_FAKE_ACCOUNTS[self.other.acc.login]["balance"], 1000.0)
        self.assertEqual(PammInvestment.objects.get().status, "failed")
