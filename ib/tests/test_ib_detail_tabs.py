from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, TradingAccount, Transaction, Wallet, WalletEntry
from clients.tests import make_owner
from ib.models import IBPlan, IBProfile
from mt5.models import MT5Group


@override_settings(CRM_MT5_FAKE="1")
class IBDetailTabsTests(TestCase):
    def setUp(self):
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True)))
        user = get_user_model().objects.create_user("ibman", password="p" * 12, first_name="Ibra", last_name="Him", email="ibra@x.io")
        self.c = Client.objects.create(user=user, country="India", phone="+971500000001")
        self.plan = IBPlan.objects.create(name="Standard", per_lot=Decimal("0"), auto_payout=False)
        self.ib = IBProfile.objects.create(client=self.c, code=IBProfile.new_code(), status="active", plan=self.plan)

    def test_header_tabs_and_steps(self):
        page = self.client.get(reverse("staff_ib_detail", args=[self.ib.pk]))
        for text in ("IB Account", self.ib.code, "Ibra Him", "ibra@x.io", "Onboarding", "Trading accounts", "Deposits &amp; withdrawals", "Wallet", "Address",
                     "Application received", "Proof from the applicant", "Approved and active", "Rebate rule", "Standard", 'data-pane="rebate"', 'data-pane="network"',
                     'data-pane="clients"', 'data-pane="money"', "Applicant and status"):
            self.assertContains(page, text)

    def test_own_accounts_transactions_and_wallet_show_up(self):
        group = MT5Group.objects.create(name="real\\x\\A")
        acc = TradingAccount.objects.create(client=self.c, login=910123, kind="live", status="active", group=group, leverage=100, last_balance=250.5)
        Transaction.objects.create(client=self.c, account=acc, type="deposit", amount=Decimal("100"), status="completed", method="bank")
        Wallet.objects.update_or_create(client=self.c, defaults={"balance": Decimal("12.50")})
        WalletEntry.objects.create(client=self.c, amount=Decimal("12.50"), kind="ib", note="partner earnings")
        page = self.client.get(reverse("staff_ib_detail", args=[self.ib.pk]))
        for text in ("910123", "250.50", "Deposit", "12.50", "partner earnings"):
            self.assertContains(page, text)

    def test_a_pending_application_shows_the_open_steps_and_a_sub_ib_shows_its_parent_rule(self):
        self.ib.status = "pending"
        self.ib.approved_at = None
        self.ib.save()
        self.assertContains(self.client.get(reverse("staff_ib_detail", args=[self.ib.pk])), "waiting for your decision")
        user = get_user_model().objects.create_user("subman", password="p" * 12, first_name="Sub", last_name="Man", email="sub@x.io")
        sub = IBProfile.objects.create(client=Client.objects.create(user=user, country="India"), code=IBProfile.new_code(), status="active", parent=self.ib)
        page = self.client.get(reverse("staff_ib_detail", args=[sub.pk]))
        self.assertContains(page, f"from {self.ib.code}")

    def test_the_setup_guide_lists_the_steps_and_what_is_done(self):
        from ib.models import SymbolGroup
        page = self.client.get(reverse("staff_ib_detail", args=[self.ib.pk]))
        for text in ("Set this IB up, step by step", "Symbol groups", "Rebate rule", "Give the rule to this IB", "Account types", "MT5 group of this IB", "Clients", "None yet.", "Now on: Standard."):
            self.assertContains(page, text)
        self.assertEqual(page.context["guide"]["groups"], 0)
