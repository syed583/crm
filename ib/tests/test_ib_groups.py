"""Each IB has its own MT5 group with a markup per symbol family; a sub-IB's markup and rebate stay within its parent's."""

from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import AccountRuleError, open_account
from ib.models import IBProfile, IBSpreadOption
from ib.services import accept_invitation, approve_ib, change_ib_markup, create_ib_group, invitation_for, invite_sub_ib, set_spread
from ib.tests import test_spread as spread_tests
from ib.tests.test_spread import BS
from mt5 import admin_service
from mt5.manager_service import _FAKE_ACCOUNTS
from mt5.models import GroupMapping

MARKUP = {"forex": 10, "gold": 20, "silver": 20, "indices": 5}


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class IBGroupTests(TestCase):
    _add_option = spread_tests.IBSpreadTests._add_option

    def setUp(self):
        spread_tests.IBSpreadTests.setUp(self)
        admin_service._FAKE_ENTRIES.clear()
        self.addCleanup(admin_service._FAKE_ENTRIES.clear)
        self.template = self.mapping.group.name
        self.client.force_login(self.staff)

    def make_group(self, ib, markups=MARKUP, name=None):
        return create_ib_group(ib, name=name or BS.join(["real", "IB", ib.code]), template=self.template if not (ib.parent_id and ib.parent.mt5_group_id)
                               else ib.parent.mt5_group.name, markups=markups, actor=self.staff)

    def sub_ib(self, markups, rates=None):
        self.ib.can_invite = True
        self.ib.save(update_fields=["can_invite"])
        inv, token = invite_sub_ib(self.ib, name="Sub", email="", country="AE", rates=rates or {"base": "1"}, created_by=self.staff, markups=markups)
        u = get_user_model().objects.create_user("subby", password="p" * 12, email="sub@x.io", first_name="Sub")
        sub = accept_invitation(invitation_for(token), Client.objects.create(user=u, country="AE", kyc_status="approved"))
        return approve_ib(sub, plan=None, payout_account=None, actor=self.staff)

    def test_staff_create_the_ib_group_with_markup_per_family_and_clients_move_in(self):
        u = get_user_model().objects.create_user("tom", password="p" * 12, email="tom@x.io", first_name="Tom")
        tom = Client.objects.create(user=u, country="AE", kyc_status="approved", referred_by=self.ib)
        old_acc, _ = open_account(tom, self.mapping, self.lev, "live", actor=self.staff)
        r = self.client.post(reverse("staff_ib_detail", args=[self.ib.pk]), {"action": "create_group", "name": BS.join(["real", "IB", self.ib.code]),
                             "template": self.template, "confirm": "on", **{"markup_" + k: str(v) for k, v in MARKUP.items()}}, follow=True)
        self.assertContains(r, "created on MT5 with the markup")
        self.ib.refresh_from_db()
        group = self.ib.mt5_group
        self.assertEqual(group.name, BS.join(["real", "IB", self.ib.code]))
        entries = admin_service._FAKE_ENTRIES[group.name]
        self.assertEqual((entries["Forex" + BS + "*"], entries["Metals" + BS + "*"], entries["Indices" + BS + "*"], entries["Crypto" + BS + "*"]), (10, 20, 5, 0))
        self.assertEqual(self.ib.markup, MARKUP)
        mapping = GroupMapping.objects.get(group=group)
        self.assertEqual((mapping.kind, mapping.open_for_new_accounts), ("live", False))      # only this IB's clients
        old_acc.refresh_from_db()
        self.assertEqual(old_acc.group, group)                                                    # the client's account moved in
        new_acc, _ = open_account(tom, self.mapping, self.lev, "live", actor=self.staff)
        self.assertEqual((new_acc.group, _FAKE_ACCOUNTS[new_acc.login]["group"]), (group, group.name))   # and new ones open there

    def test_a_setting_holding_two_families_with_different_markups_is_refused(self):
        with self.assertRaisesMessage(AccountRuleError, "Metals"):
            self.make_group(self.ib, {"gold": 20, "silver": 10})
        self.ib.refresh_from_db()
        self.assertIsNone(self.ib.mt5_group)
        self.assertNotIn(BS.join(["real", "IB", self.ib.code]), admin_service._FAKE_GROUPS)      # nothing was created

    def test_a_sub_ib_gets_neither_more_markup_nor_more_rebate_than_its_parent(self):
        self.make_group(self.ib)
        self.ib.refresh_from_db()
        with self.assertRaisesMessage(AccountRuleError, "cannot be higher"):
            self.sub_ib({"forex": 11})                                                            # markup above the parent's
        with self.assertRaisesMessage(AccountRuleError, "cannot be above"):
            self.sub_ib({"forex": 5}, rates={"base": "3"})                                         # rebate above the parent's 2 USD
        sub = self.sub_ib({"forex": 8, "gold": 15, "silver": 15})
        self.assertEqual(sub.markup, {"forex": 8, "gold": 15, "silver": 15})
        with self.assertRaisesMessage(AccountRuleError, "cannot be higher"):
            self.make_group(sub, {"forex": 12})
        group, _ = self.make_group(sub, sub.markup)
        self.assertEqual(admin_service._FAKE_ENTRIES[group.name]["Forex" + BS + "*"], 8)
        with self.assertRaisesMessage(AccountRuleError, "Lower"):
            change_ib_markup(self.ib, {"forex": 5, "gold": 20, "silver": 20}, actor=self.staff)   # below the sub-IB's 8 on forex
        change_ib_markup(self.ib, {"forex": 12, "gold": 20, "silver": 20, "indices": 5}, actor=self.staff)
        self.assertEqual(admin_service._FAKE_ENTRIES[self.ib.mt5_group.name]["Forex" + BS + "*"], 12)

    def test_a_sub_ib_cannot_pick_a_wider_shared_spread_than_its_parent(self):
        self._add_option()                                                                         # +10 points on everything
        option = IBSpreadOption.objects.get()
        self.make_group(self.ib, {"forex": 20})                                                    # nothing on gold, indices ...
        self.ib.refresh_from_db()
        sub = self.sub_ib({})
        with self.assertRaisesMessage(AccountRuleError, "cannot be higher"):
            set_spread(sub, option, actor=self.staff)

    def test_the_check_command_shows_the_group_layout(self):
        out = StringIO()
        call_command("show_group_symbols", self.template, stdout=out)
        text = out.getvalue()
        self.assertIn("Metals" + BS + "* | markup now 0 | covers: Gold, Silver  <- several families", text)
        self.assertIn("Nothing was changed.", text)

    def test_the_partner_page_says_no_instead_of_failing(self):
        self._add_option()
        option = IBSpreadOption.objects.get()
        sub = self.sub_ib({})
        self.client.force_login(sub.client.user)
        r = self.client.post(reverse("partner_home"), {"action": "spread", "spread": option.pk}, follow=True)
        self.assertContains(r, "cannot be higher")
        sub.refresh_from_db()
        self.assertIsNone(sub.spread_option)
