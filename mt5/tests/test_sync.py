"""The CRM keeps itself in step with MT5, reading only: new groups daily (closed), balances and P/L every 15 minutes."""

import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, TradingAccount
from clients.tests import make_owner
from core.models import Setting
from mt5 import sync
from mt5.importer import ImportError_, import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, _FAKE_POSITIONS, PositionInfo
from mt5.models import GroupMapping, MT5Group, ProductTier
from mt5.tests.test_importer import SAMPLE

BS = chr(92)
NEW = f"real{BS}MX{BS}MX-NEW-USD-A"


@override_settings(CRM_MT5_FAKE="1")
class GroupSyncTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.first = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.first.product = ProductTier.objects.create(name="Standard", sort_order=1)
        self.first.open_for_new_accounts = True
        self.first.save()

    def server(self, *extra):
        groups = [dict(g, account_count=g["account_count"] + 1) for g in SAMPLE["groups"]] + [{"name": n, "currency": "USD", "account_count": 2} for n in extra]
        return lambda: {"groups": groups, "total_accounts": 9, "server_name": "Test"}

    def test_new_groups_come_in_closed_and_existing_settings_are_kept(self):
        msg = sync.sync_groups(force=True, fetch=self.server(NEW))
        self.assertIn("1 new", msg)
        self.assertIn(NEW, msg)
        new = GroupMapping.objects.get(group__name=NEW)
        self.assertFalse(new.open_for_new_accounts)                       # nobody can open an account there yet
        self.first.refresh_from_db()
        self.assertTrue(self.first.open_for_new_accounts)                 # the owner's settings are untouched
        self.assertEqual(self.first.product.name, "Standard")
        self.assertEqual(MT5Group.objects.get(name=SAMPLE["groups"][0]["name"]).account_count, 4)    # counts refreshed
        self.assertEqual(sync.new_groups_waiting(), [NEW])
        new.product = self.first.product
        new.save()
        self.assertEqual(sync.new_groups_waiting(), [])                   # set up: the notice goes away

    def test_once_a_day_and_a_failed_read_retries_in_an_hour(self):
        sync.sync_groups(force=True, fetch=self.server())
        self.assertEqual(sync.sync_groups(fetch=self.server(NEW)), "checked today already")
        self.assertFalse(MT5Group.objects.filter(name=NEW).exists())
        Setting.set(sync.GROUPS_KEY, "0")

        def down():
            raise ImportError_("could not connect")
        self.assertIn("try again in an hour", sync.sync_groups(fetch=down))
        waited = time.time() - int(Setting.get(sync.GROUPS_KEY))
        self.assertAlmostEqual(waited, sync.GROUPS_EVERY - sync.RETRY_AFTER, delta=5)
        self.assertEqual(sync.sync_groups(fetch=self.server(NEW)), "checked today already")   # not hammering MT5
        self.assertIn("skipped", sync.sync_groups(force=True))           # test mode never reads a real server

    def test_the_dashboard_shows_groups_waiting_to_be_set_up(self):
        sync.sync_groups(force=True, fetch=self.server(NEW))
        owner = make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True))
        self.client.force_login(owner)
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "1 new MT5 group found, waiting to be set up")
        self.assertContains(r, "MX-NEW-USD-A")


@override_settings(CRM_MT5_FAKE="1")
class BalanceSyncTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        u = get_user_model().objects.create_user("amy", password="p" * 12, email="a@x.io")
        self.c = Client.objects.create(user=u, country="AE")
        group = MT5Group.objects.get(name=SAMPLE["groups"][0]["name"])
        self.acc = TradingAccount.objects.create(client=self.c, login=990011, kind="live", group=group, leverage=100, backend="fake")
        self.closed = TradingAccount.objects.create(client=self.c, login=990012, kind="live", group=group, leverage=100, backend="fake", status="disabled")
        _FAKE_ACCOUNTS[990011] = {"name": "Amy", "email": "a@x.io", "group": group.name, "leverage": 100, "balance": 1000.0, "credit": 50.0, "deals": []}
        _FAKE_POSITIONS[990011] = [PositionInfo(ticket=1, symbol="EURUSD", side="buy", volume_lots=1.0, price_open=1.1, price_current=1.09, profit=-35.5, swap=0.0, opened_at=0)]
        self.addCleanup(_FAKE_ACCOUNTS.pop, 990011, None)
        self.addCleanup(_FAKE_POSITIONS.pop, 990011, None)

    def test_balance_equity_credit_and_floating_pl_are_refreshed_read_only(self):
        with mock.patch("mt5.manager_service.FakeManagerService.balance_operation") as money, \
             mock.patch("mt5.manager_service.FakeManagerService.create_account") as create:
            msg = sync.sync_accounts(force=True)
        self.assertEqual(msg, "1 account(s) refreshed")
        money.assert_not_called()
        create.assert_not_called()
        self.acc.refresh_from_db()
        self.assertEqual((self.acc.last_balance, self.acc.last_credit, self.acc.last_profit), (1000.0, 50.0, -35.5))
        self.assertAlmostEqual(self.acc.last_equity, 1014.5)
        self.assertIsNotNone(self.acc.last_synced_at)
        self.closed.refresh_from_db()
        self.assertIsNone(self.closed.last_synced_at)                     # disabled accounts are left alone
        self.assertEqual(sync.sync_accounts(), "refreshed less than 15 minutes ago")

    def test_the_staff_client_page_shows_floating_pl(self):
        sync.sync_accounts(force=True)
        owner = make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True))
        self.client.force_login(owner)
        r = self.client.get(reverse("staff_client_detail", args=[self.c.pk]))
        self.assertContains(r, "Floating P/L")
        self.assertContains(r, "-35.50")
