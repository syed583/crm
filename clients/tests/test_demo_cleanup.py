"""A client who moves from a demo to a live account has the demo account deleted, if the Owner's setting says so."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import demo_cleanup
from clients.models import AuditLog, Client, TradingAccount
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from core.models import Setting
from mt5.importer import import_groups
from mt5.manager_service import FakeManagerService, ManagerServiceError, _FAKE_ACCOUNTS, _FAKE_POSITIONS
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading.models import Contest, ContestEntry


@override_settings(CRM_MT5_FAKE="1")
class DemoCleanupTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        names = [g["name"] for g in SAMPLE["groups"]]
        self.live_map = GroupMapping.objects.get(group__name=names[0])
        self.demo_map = GroupMapping.objects.get(group__name=names[1])
        self.live_map.kind, self.live_map.open_for_new_accounts = "live", True
        self.live_map.save()
        self.demo_map.kind, self.demo_map.open_for_new_accounts = "demo", True
        self.demo_map.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.c = Client.objects.create(user=get_user_model().objects.create_user("dee", password="p" * 12, first_name="Dee", email="dee@x.io"), country="AE", kyc_status="approved")
        self.demo, _ = open_account(self.c, self.demo_map, self.lev, "demo", actor=None)

    def live(self, client=None):
        return open_account(client or self.c, self.live_map, self.lev, "live", actor=None)[0]

    def test_the_default_removes_the_demo_account_when_the_live_one_opens(self):
        self.assertEqual(demo_cleanup.mode(), "live_opened")                      # nothing saved in Settings: the default
        live = self.live()
        self.assertNotIn(self.demo.login, _FAKE_ACCOUNTS)
        self.demo.refresh_from_db()
        self.assertEqual(self.demo.status, "disabled")
        self.assertEqual(live.removed_demos, [self.demo.login])

    def test_off_in_settings_keeps_the_demo_account_next_to_the_live_one(self):
        Setting.set("demo_cleanup", "off")
        self.assertEqual(demo_cleanup.mode(), "off")
        live = self.live()
        self.assertIn(self.demo.login, _FAKE_ACCOUNTS)
        self.demo.refresh_from_db()
        self.assertEqual(self.demo.status, "active")
        self.assertEqual(live.removed_demos, [])

    def test_live_opened_removes_the_demo_account_at_once_when_the_live_account_opens(self):
        Setting.set("demo_cleanup", "live_opened")
        self.assertIn(self.demo.login, _FAKE_ACCOUNTS)
        live = self.live()
        self.assertNotIn(self.demo.login, _FAKE_ACCOUNTS)                      # deleted on the (fake) MT5 server
        self.demo.refresh_from_db()
        self.assertEqual(self.demo.status, "disabled")                           # and closed here; its history stays
        self.assertEqual(live.removed_demos, [self.demo.login])
        self.assertIn(live.login, _FAKE_ACCOUNTS)
        self.assertTrue(AuditLog.objects.filter(action="demo_account_removed", client=self.c).exists())
        self.assertEqual(self.c.accounts.filter(kind="demo", status="active").count(), 0)

    def test_off_keeps_it_and_first_deposit_waits_for_a_real_deposit(self):
        Setting.set("demo_cleanup", "off")
        self.live()
        self.assertIn(self.demo.login, _FAKE_ACCOUNTS)
        self.demo.refresh_from_db()
        self.assertEqual(self.demo.status, "active")
        Setting.set("demo_cleanup", "first_deposit")
        live = self.c.accounts.get(kind="live")
        staff_post_transaction(live, "deposit", __import__("decimal").Decimal("10"), method="internal", reference="move", note="", actor=self.staff)
        self.assertIn(self.demo.login, _FAKE_ACCOUNTS)                          # an internal movement is not a deposit
        staff_post_transaction(live, "deposit", __import__("decimal").Decimal("100"), method="bank", reference="", note="", actor=self.staff)
        self.assertNotIn(self.demo.login, _FAKE_ACCOUNTS)
        self.demo.refresh_from_db()
        self.assertEqual(self.demo.status, "disabled")

    def test_it_only_touches_this_clients_own_demo_accounts_never_a_live_one(self):
        Setting.set("demo_cleanup", "live_opened")          # the Owner chose to delete demo accounts
        other = Client.objects.create(user=get_user_model().objects.create_user("oz", password="p" * 12, email="oz@x.io"), country="AE", kyc_status="approved")
        their_demo, _ = open_account(other, self.demo_map, self.lev, "demo", actor=None)
        live = self.live()
        self.assertIn(their_demo.login, _FAKE_ACCOUNTS)
        self.assertIn(live.login, _FAKE_ACCOUNTS)
        self.assertEqual(TradingAccount.objects.get(pk=live.pk).status, "active")

    def test_safety_checks_keep_the_account_when_anything_is_unclear(self):
        Setting.set("demo_cleanup", "live_opened")          # the Owner chose to delete demo accounts
        # 1. MT5 now holds it in another group
        _FAKE_ACCOUNTS[self.demo.login]["group"] = self.live_map.group.name
        live = self.live()
        self.assertIn(self.demo.login, _FAKE_ACCOUNTS)
        self.assertEqual(live.removed_demos, [])
        self.assertTrue(AuditLog.objects.filter(action="demo_account_kept", detail__contains="another group").exists())
        _FAKE_ACCOUNTS[self.demo.login]["group"] = self.demo_map.group.name
        # 2. it is in a competition
        contest = Contest.objects.create(name="C", starts_at="2026-01-01T00:00:00Z", ends_at="2027-01-01T00:00:00Z")
        ContestEntry.objects.create(contest=contest, client=self.c, account=self.demo, start_equity=100.0)
        self.assertEqual(demo_cleanup.remove_demo_accounts(self.c), [])
        ContestEntry.objects.all().delete()
        # 3. MT5 refuses (open positions): kept, nothing breaks
        _FAKE_POSITIONS[self.demo.login] = [object()]
        self.assertEqual(demo_cleanup.remove_demo_accounts(self.c), [])
        self.demo.refresh_from_db()
        self.assertEqual(self.demo.status, "active")
        _FAKE_POSITIONS.pop(self.demo.login)
        # 4. a demo mapped as live is never deleted
        self.demo_map.kind = "live"
        self.demo_map.save()
        self.assertEqual(demo_cleanup.remove_demo_accounts(self.c), [])
        self.demo_map.kind = "demo"
        self.demo_map.save()
        self.assertEqual(demo_cleanup.remove_demo_accounts(self.c), [self.demo.login])

    def test_a_server_problem_never_stops_the_live_account_from_opening(self):
        Setting.set("demo_cleanup", "live_opened")          # the Owner chose to delete demo accounts
        with mock.patch.object(FakeManagerService, "delete_account", side_effect=ManagerServiceError("busy")):
            live = self.live()
        self.assertIn(live.login, _FAKE_ACCOUNTS)
        self.assertEqual(live.removed_demos, [])
        self.assertTrue(AuditLog.objects.filter(action="demo_account_kept", detail__contains="busy").exists())

    def test_the_client_is_told_and_the_owner_can_set_it_in_settings(self):
        Setting.set("demo_cleanup", "live_opened")          # the Owner chose to delete demo accounts
        self.client.force_login(self.c.user)
        r = self.client.post(reverse("client_open_account", args=["live"]), {"mapping": self.live_map.pk, "leverage": self.lev.pk}, follow=True)
        self.assertContains(r, f"Your demo account {self.demo.login} was removed")
        self.client.force_login(self.staff)
        page = self.client.get(reverse("settings_general"))
        self.assertContains(page, "When a client moves on to a real account")
        self.client.post(reverse("settings_general"), {"demo_cleanup": "off", "company_name": "X"})
        self.assertEqual(demo_cleanup.mode(), "off")
