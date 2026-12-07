"""Creating, editing and removing MT5 groups, and moving accounts between them (fake backend)."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client, TradingAccount
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from mt5 import admin_service
from mt5.group_admin import GroupRuleError, create_group, edit_group, move_account, remove_group
from mt5.importer import import_groups
from mt5.manager_service import PositionInfo, _FAKE_ACCOUNTS, _FAKE_POSITIONS
from mt5.models import GroupMapping, LeverageOption, MT5Group
from mt5.tests.test_importer import SAMPLE

BS = chr(92)


@override_settings(CRM_MT5_FAKE="1")
class GroupAdminTests(TestCase):
    def setUp(self):
        admin_service._FAKE_GROUPS.clear()
        _FAKE_ACCOUNTS.clear()
        _FAKE_POSITIONS.clear()
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.src = MT5Group.objects.get(name=SAMPLE["groups"][0]["name"])
        GroupMapping.objects.filter(group=self.src).update(kind="live", open_for_new_accounts=True)
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("gina", password="p" * 12, first_name="Gina", email="g@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.acc, _ = open_account(self.c, GroupMapping.objects.get(group=self.src), self.lev, "live", actor=self.staff)
        self.new_name = BS.join(["real", "CRMTEST", "Std-B"])

    def test_create_edit_move_and_remove(self):
        g = create_group(self.new_name, self.src.name, actor=self.staff)
        self.assertEqual((g.name, g.currency), (self.new_name, self.src.currency))
        self.assertTrue(GroupMapping.objects.filter(group=g).exists())
        with self.assertRaises(GroupRuleError):
            create_group(self.new_name, self.src.name, actor=self.staff)               # never overwrite an existing group
        g = edit_group(g, connection=True, margin_call=80, stop_out=40, actor=self.staff)
        self.assertEqual((g.margin_call, g.margin_stop_out), (80, 40))
        with self.assertRaises(GroupRuleError):
            edit_group(g, connection=True, margin_call=30, stop_out=50, actor=self.staff)

        old = move_account(self.acc.login, g, actor=self.staff)
        self.acc.refresh_from_db()
        self.assertEqual((old, self.acc.group, _FAKE_ACCOUNTS[self.acc.login]["group"]), (self.src.name, g, g.name))

        with self.assertRaises(GroupRuleError):
            remove_group(g, typed_name=g.name, actor=self.staff)                        # not empty
        move_account(self.acc.login, self.src, actor=self.staff)
        with self.assertRaises(GroupRuleError):
            remove_group(g, typed_name="wrong", actor=self.staff)                       # name not typed
        remove_group(g, typed_name=g.name, actor=self.staff)
        g.refresh_from_db()
        self.assertFalse(g.present_in_last_import)
        self.assertIsNone(admin_service._FAKE_GROUPS.get(g.name))
        for action in ("mt5_group_created", "mt5_group_edited", "account_group_moved", "mt5_group_removed"):
            self.assertTrue(AuditLog.objects.filter(action=action).exists(), action)

    def test_move_is_refused_when_unsafe(self):
        g = create_group(self.new_name, self.src.name, actor=self.staff)
        _FAKE_POSITIONS[self.acc.login] = [PositionInfo(ticket=1, symbol="EURUSD", side="buy", volume_lots=1.0, price_open=1.1,
                                                        price_current=1.1, profit=0.0, swap=0.0, opened_at=0)]
        with self.assertRaises(GroupRuleError):
            move_account(self.acc.login, g, actor=self.staff)                           # open position
        _FAKE_POSITIONS[self.acc.login] = []
        demo = MT5Group.objects.create(name=BS.join(["demo", "CRM", "D1"]), currency="USD", permissions_flags=2)
        with self.assertRaises(GroupRuleError):
            move_account(self.acc.login, demo, actor=self.staff)                        # real never becomes demo
        g.permissions_flags = 0
        g.save(update_fields=["permissions_flags"])
        with self.assertRaises(GroupRuleError):
            move_account(self.acc.login, g, actor=self.staff)                           # target blocks login

    def test_names_are_validated(self):
        for bad in ("coverage" + BS + "x", "demo" + BS + "x", "real" + BS, "real" + BS + "a*b", "real"):
            with self.assertRaises(GroupRuleError):
                create_group(bad, self.src.name, actor=self.staff)

    def test_pages_are_owner_only(self):
        self.client.force_login(self.c.user)
        for url in (reverse("mt5_groups"), reverse("mt5_group_edit", args=[self.src.pk]), reverse("mt5_account_move", args=[self.acc.login])):
            self.assertNotEqual(self.client.get(url).status_code, 200)
        plain = get_user_model().objects.create_user("helper", password="s" * 12, is_staff=True)
        self.client.force_login(plain)
        self.assertNotEqual(self.client.get(reverse("mt5_groups")).status_code, 200)
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("mt5_groups")), "Create a group")
        self.assertContains(self.client.get(reverse("mt5_group_edit", args=[self.src.pk])), "Remove this group")
        self.assertContains(self.client.get(reverse("mt5_account_move", args=[self.acc.login])), "Move account")
        # nothing changes without the confirmation tick
        g = create_group(self.new_name, self.src.name, actor=self.staff)
        r = self.client.post(reverse("mt5_account_move", args=[self.acc.login]), {"group": g.pk}, follow=True)
        self.assertContains(r, "Tick the box")
        self.assertEqual(_FAKE_ACCOUNTS[self.acc.login]["group"], self.src.name)

    def test_demo_money_stays_out_of_client_totals(self):
        demo = MT5Group.objects.create(name=BS.join(["demo", "CRM", "D1"]), currency="USD", permissions_flags=2)
        m = GroupMapping.objects.create(group=demo, kind="demo", open_for_new_accounts=True)
        d, _ = open_account(self.c, m, self.lev, "demo", actor=self.staff)
        staff_post_transaction(d, "deposit", Decimal("100000"), method="internal", reference="demo", note="", actor=self.staff)
        staff_post_transaction(self.acc, "deposit", Decimal("50"), method="bank", reference="", note="", actor=self.staff)
        self.client.force_login(self.c.user)
        self.assertEqual(self.client.get(reverse("client_home")).context["hero"]["balance"], 50)
        self.assertEqual(self.client.get(reverse("client_money")).context["totals"]["deposited"], Decimal("50"))
        self.assertEqual(self.client.get(reverse("client_summary")).context["totals"]["balance"], 50)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("dashboard")).context["finance"]["deposits"], Decimal("50"))
