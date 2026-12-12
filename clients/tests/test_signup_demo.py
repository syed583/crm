"""A new client gets one demo account right at sign-up, and it is deleted when they open a live account."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client, TradingAccount
from clients.services import open_account, open_signup_demo
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import ManagerServiceError, _FAKE_ACCOUNTS
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

PASSWORD = "Very-strong-pass-123"


def signup(email="new@x.io"):
    return {"first_name": "New", "last_name": "Person", "email": email, "dial_code": "+971", "phone": "500000009", "country": "India",
            "date_of_birth": "1990-01-01", "password1": PASSWORD, "password2": PASSWORD, "accept_terms": "on"}


@override_settings(CRM_MT5_FAKE="1")
class SignupDemoTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        names = [g["name"] for g in SAMPLE["groups"]]
        self.live_map = GroupMapping.objects.get(group__name=names[0])
        self.demo_map = GroupMapping.objects.get(group__name=names[1])
        GroupMapping.objects.filter(pk=self.live_map.pk).update(kind="live", open_for_new_accounts=True)
        GroupMapping.objects.filter(pk=self.demo_map.pk).update(kind="demo", open_for_new_accounts=True)
        self.live_map.refresh_from_db()
        self.demo_map.refresh_from_db()
        self.addCleanup(lambda: [_FAKE_ACCOUNTS.pop(k) for k in list(_FAKE_ACCOUNTS) if k >= 900001])

    def test_a_new_client_gets_one_demo_account_and_sees_its_login_once(self):
        r = self.client.post(reverse("register"), signup(), follow=True)
        client = Client.objects.get(user__email="new@x.io")
        demo = client.accounts.get(kind="demo")
        self.assertEqual((demo.status, demo.group_id), ("active", self.demo_map.group_id))
        self.assertIn(demo.login, _FAKE_ACCOUNTS)                              # really created on the (fake) MT5 server
        self.assertRedirects(r, reverse("client_account_created", args=[demo.pk]))
        self.assertContains(r, str(demo.login))                                # the login and passwords, shown once
        self.assertContains(r, "Your demo account is ready")
        self.assertEqual(client.accounts.filter(kind="demo").count(), 1)
        again = self.client.get(reverse("client_account_created", args=[demo.pk]), follow=True)
        self.assertContains(again, "shown once already")                       # not shown a second time

    def test_without_an_open_demo_group_signing_up_still_works_and_staff_can_see_why(self):
        GroupMapping.objects.filter(pk=self.demo_map.pk).update(open_for_new_accounts=False)
        r = self.client.post(reverse("register"), signup("nodemo@x.io"), follow=True)
        client = Client.objects.get(user__email="nodemo@x.io")
        self.assertRedirects(r, reverse("client_home"))
        self.assertEqual(client.accounts.count(), 0)
        note = AuditLog.objects.get(action="demo_not_available", client=client)
        self.assertIn("open_demo_groups", note.detail)

    def test_an_mt5_failure_never_stops_the_sign_up(self):
        with mock.patch("clients.services.open_account", side_effect=ManagerServiceError("MT5 did not answer")):
            r = self.client.post(reverse("register"), signup("down@x.io"), follow=True)
        client = Client.objects.get(user__email="down@x.io")
        self.assertRedirects(r, reverse("client_home"))
        self.assertIn("MT5 did not answer", AuditLog.objects.get(action="demo_not_available", client=client).detail)
        self.assertContains(r, "open a demo account right away")               # the button on the home page is still there

    def test_a_client_who_has_a_demo_account_is_not_given_a_second(self):
        user = get_user_model().objects.create_user("has@x.io", password=PASSWORD, email="has@x.io")
        client = Client.objects.create(user=user, country="AE")
        self.assertIsNotNone(open_signup_demo(client))
        self.assertIsNone(open_signup_demo(client))
        self.assertEqual(client.accounts.filter(kind="demo").count(), 1)

    def test_the_demo_account_is_deleted_when_the_client_opens_a_live_account(self):
        self.client.post(reverse("register"), signup("live@x.io"))
        client = Client.objects.get(user__email="live@x.io")
        demo = client.accounts.get(kind="demo")
        Client.objects.filter(pk=client.pk).update(kyc_status="approved")
        client.refresh_from_db()
        staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        live, _ = open_account(client, self.live_map, self.lev, "live", actor=staff)
        self.assertEqual(live.removed_demos, [demo.login])
        self.assertNotIn(demo.login, _FAKE_ACCOUNTS)                           # deleted on MT5
        demo.refresh_from_db()
        self.assertEqual(demo.status, "disabled")
        self.assertEqual(client.accounts.filter(kind="demo", status="active").count(), 0)
        self.assertEqual(client.accounts.filter(kind="live", status="active").count(), 1)

    def test_the_launch_check_warns_when_no_demo_group_is_open(self):
        from io import StringIO
        from django.core.management import call_command
        GroupMapping.objects.filter(pk=self.demo_map.pk).update(open_for_new_accounts=False)
        out = StringIO()
        try:
            call_command("check_launch", stdout=out)
        except SystemExit:
            pass
        self.assertIn("A demo group is open for new accounts", out.getvalue())


@override_settings(CRM_MT5_FAKE="1")
class DemoStartingBalanceTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        names = [g["name"] for g in SAMPLE["groups"]]
        self.demo_map = GroupMapping.objects.get(group__name=names[1])
        self.live_map = GroupMapping.objects.get(group__name=names[0])
        GroupMapping.objects.filter(pk=self.demo_map.pk).update(kind="demo", open_for_new_accounts=True)
        GroupMapping.objects.filter(pk=self.live_map.pk).update(kind="live", open_for_new_accounts=True)
        self.demo_map.refresh_from_db()
        self.live_map.refresh_from_db()
        user = get_user_model().objects.create_user("dee@x.io", password=PASSWORD, email="dee@x.io", first_name="Dee")
        self.c = Client.objects.create(user=user, country="AE", kyc_status="approved")
        self.addCleanup(lambda: [_FAKE_ACCOUNTS.pop(k) for k in list(_FAKE_ACCOUNTS) if k >= 900001])

    def demo(self, client=None):
        return open_account(client or self.c, self.demo_map, self.lev, "demo", actor=None)[0]

    def test_a_new_demo_account_starts_with_10000_practice_money_by_default(self):
        from clients.models import Transaction
        acc = self.demo()
        self.assertEqual(_FAKE_ACCOUNTS[acc.login]["balance"], 10000.0)         # on the (fake) MT5 server
        acc.refresh_from_db()
        self.assertEqual(acc.last_balance, 10000.0)
        self.assertEqual(acc.demo_funded, 10000.0)
        self.assertTrue(AuditLog.objects.filter(action="demo_funded", account=acc).exists())
        self.assertEqual(Transaction.objects.count(), 0)                        # practice money is not a deposit: no wallet, no reports, no partner commission

    def test_a_live_account_gets_no_starting_balance(self):
        live = open_account(self.c, self.live_map, self.lev, "live", actor=None)[0]
        self.assertEqual(_FAKE_ACCOUNTS[live.login]["balance"], 0.0)
        self.assertEqual(live.demo_funded, 0.0)

    def test_the_amount_comes_from_settings(self):
        from core.models import Setting
        for value, expected in (("2500", 2500.0), ("0", 0.0), ("abc", 10000.0), ("-5", 10000.0), ("5,000", 5000.0), ("99999999", 10000.0)):
            Setting.set("demo_start_balance", value)
            user = get_user_model().objects.create_user(f"u{value}@x.io", password=PASSWORD, email=f"u{value}@x.io")
            client = Client.objects.create(user=user, country="AE")
            acc = self.demo(client)
            self.assertEqual(_FAKE_ACCOUNTS[acc.login]["balance"], expected, value)

    def test_a_funding_failure_keeps_the_account_and_is_logged(self):
        from mt5.manager_service import FakeManagerService
        with mock.patch.object(FakeManagerService, "balance_operation", side_effect=ManagerServiceError("MT5 refused the balance operation")):
            acc = self.demo()
        self.assertEqual(acc.status, "active")
        self.assertEqual(acc.demo_funded, 0.0)
        self.assertIn("MT5 refused the balance operation", AuditLog.objects.get(action="demo_funding_failed", account=acc).detail)

    def test_signing_up_says_how_much_practice_money_the_demo_has(self):
        GroupMapping.objects.filter(pk=self.demo_map.pk).update(open_for_new_accounts=True)
        r = self.client.post(reverse("register"), signup("rich@x.io"), follow=True)
        self.assertContains(r, "10,000 USD of practice money")
        acc = Client.objects.get(user__email="rich@x.io").accounts.get(kind="demo")
        self.assertEqual(_FAKE_ACCOUNTS[acc.login]["balance"], 10000.0)

    def test_the_owner_sets_the_amount_in_settings_and_a_bad_value_is_refused(self):
        owner = make_owner(get_user_model().objects.create_user("owner", password="o" * 12, is_staff=True))
        self.client.force_login(owner)
        page = self.client.get(reverse("settings_general"))
        self.assertContains(page, 'name="demo_start_balance"')
        self.assertContains(page, 'value="10000"')
        data = {k: page.context["vals"].get(k, "") for k in page.context["keys"]}
        r = self.client.post(reverse("settings_general"), {**data, "demo_start_balance": "abc"}, follow=True)
        self.assertContains(r, "must be a number from 0 to 1,000,000")
        self.assertEqual(self.client.get(reverse("settings_general")).context["vals"]["demo_start_balance"], "10000")     # nothing saved
        self.client.post(reverse("settings_general"), {**data, "demo_start_balance": "25000"})
        self.assertEqual(self.client.get(reverse("settings_general")).context["vals"]["demo_start_balance"], "25000")
