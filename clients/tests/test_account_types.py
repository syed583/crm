"""Account type cards, and the card's limits on leverage and first deposit."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import AccountRuleError, open_account, request_transaction, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption, ProductTier
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class AccountTypeTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.low, self.high = LeverageOption.objects.create(value=100), LeverageOption.objects.create(value=1000)
        product = ProductTier.objects.create(name="Raw Spread", spread_label="RAW SPREAD", min_deposit=2500, max_leverage=500,
                                             features="$10 commission per lot\n\nPriority support")
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts, self.m.product = "live", True, product
        self.m.save()
        u = get_user_model().objects.create_user("amy@x.io", password="p" * 12, email="amy@x.io", first_name="Amy")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")

    def test_card_and_limits(self):
        self.client.force_login(self.c.user)
        page = self.client.get(reverse("client_open_account", args=["live"]))
        for text in ("Raw Spread", "RAW SPREAD", "2500", "$10 commission per lot", "Priority support"):
            self.assertContains(page, text)
        with self.assertRaisesMessage(AccountRuleError, "up to 1:500"):
            open_account(self.c, self.m, self.high, "live")
        account, _ = open_account(self.c, self.m, self.low, "live")

        def ask(amount):
            return request_transaction(self.c, account, "deposit", Decimal(amount), method="bank", actor=self.c.user)

        with self.assertRaisesMessage(AccountRuleError, "at least 2500"):
            ask("2499")
        ask("2500")
        staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        staff_post_transaction(account, "deposit", Decimal("2500"), method="bank", reference="", note="", actor=staff)
        ask("50")      # only the first deposit has a minimum
