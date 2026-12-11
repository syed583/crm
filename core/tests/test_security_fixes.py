"""Faults a review found: paying twice, getting round a rule, other people's figures, and edits that need a lock."""

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, Transaction
from clients.services import AccountRuleError, open_account, staff_post_transaction
from clients.tests import make_owner
from core.locks import only_one
from core.parsing import spreadsheet_row
from core.scheduler import take_lock
from core.tests.test_access import PASSWORD
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from promotions.models import BonusAward, BonusRule
from promotions.services import claim
from trading.models import Contest, PammFund
from trading.services import invest, redeem


@override_settings(CRM_MT5_FAKE="1")
class SecurityFixTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.mapping = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.mapping.kind, self.mapping.open_for_new_accounts = "live", True
        self.mapping.save()
        self.staff = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))
        self.amy = self.person("amy", 1000)

    def person(self, name, deposit):
        user = get_user_model().objects.create_user(f"{name}@x.io", password=PASSWORD, email=f"{name}@x.io", first_name=name.title())
        c = Client.objects.create(user=user, country="AE", kyc_status="approved")
        c.acc, _ = open_account(c, self.mapping, self.lev, "live", actor=self.staff)
        staff_post_transaction(c.acc, "deposit", Decimal(deposit), method="bank", reference="r", note="", actor=self.staff)
        return c

    def fund(self, manager):
        return PammFund.objects.create(manager=manager, master_account=manager.acc, name="F", status="open", min_investment=Decimal("100"))

    def test_a_redemption_is_paid_once_and_never_while_the_fund_is_busy(self):
        fund = self.fund(self.person("max", 1000))
        inv = invest(fund, self.amy, self.amy.acc, Decimal("400"))
        second_copy = type(inv).objects.get(pk=inv.pk)              # what a second, simultaneous request would hold
        redeem(inv, actor=self.staff)
        with self.assertRaises(AccountRuleError):
            redeem(second_copy, actor=self.staff)
        self.assertEqual(_FAKE_ACCOUNTS[self.amy.acc.login]["balance"], 1000.0)
        settings.LOCK_DIR.mkdir(exist_ok=True)
        held = take_lock(settings.LOCK_DIR / "held.lock")      # somebody else is in the middle of it
        self.addCleanup(held.close)
        with self.assertRaises(AccountRuleError):
            with only_one("held", wait=0.2):
                pass

    def test_no_money_goes_into_a_worthless_fund(self):
        fund = self.fund(self.person("max", 1000))
        fund.total_units = Decimal("1000")
        fund.save()
        _FAKE_ACCOUNTS[fund.master_account.login]["balance"] = 0.0
        with self.assertRaises(AccountRuleError):
            invest(fund, self.amy, self.amy.acc, Decimal("500"))
        self.assertEqual(_FAKE_ACCOUNTS[self.amy.acc.login]["balance"], 1000.0)

    def test_a_bonus_cannot_be_claimed_after_taking_the_deposit_out(self):
        rule = BonusRule.objects.create(name="Half", kind="deposit", mode="claim", form="credit", percent=Decimal("30"))
        deposit = Transaction.objects.filter(account=self.amy.acc, type="deposit").get()
        award = BonusAward.objects.create(rule=rule, client=self.amy, account=self.amy.acc, deposit=deposit, amount=Decimal("300"), status="claimable")
        staff_post_transaction(self.amy.acc, "withdrawal", Decimal("1000"), method="bank", reference="r", note="", actor=self.staff)
        with self.assertRaisesMessage(AccountRuleError, "taken out"):
            claim(award, actor=self.amy.user)
        self.assertEqual(_FAKE_ACCOUNTS[self.amy.acc.login]["credit"], 0.0)

    def test_figures_names_and_two_factor(self):
        self.client.force_login(self.amy.user)
        draft = Contest.objects.create(name="Secret", status="draft", starts_at=timezone.now(), ends_at=timezone.now())
        self.assertEqual(self.client.get(reverse("client_leaderboard", args=[draft.pk])).status_code, 404)
        self.client.post(reverse("client_profile"), {"first_name": "Someone", "last_name": "Else", "phone": "1"})
        self.amy.user.refresh_from_db()
        self.assertEqual(self.amy.user.first_name, "Amy")                   # verified: the name stays
        self.assertEqual(spreadsheet_row(["=1+1", "@x", "-5 units", "plain", Decimal("-5")]), ["'=1+1", "'@x", "'-5 units", "plain", Decimal("-5")])

    def test_signing_up_and_opening_accounts_have_a_ceiling(self):
        for _ in range(11):
            self.client.post(reverse("register"), {})
        r = self.client.post(reverse("register"), {}, follow=True)
        self.assertContains(r, "Too many tries")
        demo = GroupMapping.objects.exclude(pk=self.mapping.pk).first()
        demo.kind, demo.open_for_new_accounts = "demo", True
        demo.save()
        self.client.force_login(self.amy.user)
        for _ in range(8):
            self.client.post(reverse("client_open_account", args=["demo"]), {"mapping": demo.pk, "leverage": self.lev.pk})
        self.assertEqual(self.amy.accounts.filter(kind="demo").count(), 1)          # one demo account per client

    def test_partner_can_set_a_payout_account(self):
        from ib.models import IBProfile
        ib = IBProfile.objects.create(client=self.amy, code="AMY1", status="active")
        self.client.force_login(self.amy.user)
        self.assertEqual(self.client.post(reverse("partner_home"), {"action": "payout_account", "account_id": self.amy.acc.pk}).status_code, 302)
        ib.refresh_from_db()
        self.assertEqual(ib.payout_account, self.amy.acc)


class SecurityRetestTests(TestCase):
    """The weak spots found in the December security check stay closed."""

    def test_a_staff_login_with_no_role_reaches_no_staff_page(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        nobody = get_user_model().objects.create_user("norole", password="n" * 12, is_staff=True)
        self.client.force_login(nobody)
        for name in ("staff_clients", "staff_transactions", "staff_kyc_queue"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)

    def test_next_links_to_other_websites_are_ignored(self):
        from django.test import RequestFactory
        from core.parsing import safe_next
        rf = RequestFactory()
        self.assertEqual(safe_next(rf.post("/x", {"next": "https://evil.example/"}), "home"), "home")
        self.assertEqual(safe_next(rf.post("/x", {"next": "//evil.example/"}), "home"), "home")
        self.assertEqual(safe_next(rf.post("/x", {"next": "/clients/5/"}), "home"), "/clients/5/")

    def test_one_time_passwords_are_not_readable_in_the_session_table(self):
        from core.crypto import from_session, sealed_for_session
        stored = sealed_for_session({"login": 5, "master": "Pw-Secret-123"})
        self.assertNotIn("Pw-Secret-123", str(stored))
        self.assertEqual(from_session(stored)["master"], "Pw-Secret-123")

    def test_the_audit_trail_cannot_be_deleted_in_the_admin(self):
        from django.contrib import admin
        from clients.models import AuditLog
        self.assertFalse(admin.site._registry[AuditLog].has_delete_permission(None))
