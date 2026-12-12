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
