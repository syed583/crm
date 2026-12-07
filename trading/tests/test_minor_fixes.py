"""Minor review fixes: bad numbers in forms give defaults, not a 500; trades closed before following are never charged."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from core.parsing import safe_int
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading.models import Strategy
from trading.services import follow, settle_fees


@override_settings(CRM_MT5_FAKE="1")
class MinorFixTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.master = self._client("master")
        self.f1 = self._client("fol")

    def _client(self, name):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal("1000"), method="bank", reference="", note="", actor=self.staff)
        c.acc = acc
        return c

    def test_safe_int(self):
        self.assertEqual((safe_int("ten", 1, 1), safe_int("-3", 1, 1), safe_int(" 7 ", 0), safe_int(None, 5)), (1, 1, 7, 5))

    def test_bad_numbers_in_forms_do_not_crash(self):
        self.client.force_login(self.f1.user)
        r = self.client.post(reverse("client_strategies"), {"action": "create", "account_id": self.f1.acc.pk, "name": "S", "fee": "20",
                                                            "max_followers": "ten", "risk_level": "low"}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Strategy.objects.get(name="S").max_followers, 0)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("staff_mt5_users"), {"page": "abc"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("group_mapping"), {"page": "x"}).status_code, 200)

    def test_trade_closed_before_following_is_not_charged(self):
        s = Strategy.objects.create(client=self.master, account=self.master.acc, name="Alpha", status="active", performance_fee_pct=Decimal("20"))
        # the follower closes a profitable trade of their own, then follows a few seconds later
        _FAKE_ACCOUNTS[self.f1.acc.login]["deals"].append(DealInfo(ticket=7001, time=int(time.time()) - 5, action=0, entry=1, symbol="EURUSD",
                                                                    volume_lots=1.0, price=1, profit=500, swap=0, commission=0, comment=""))
        sub = follow(s, self.f1, self.f1.acc, mode="ratio", ratio=Decimal("1"), max_lot=Decimal("5"))
        self.assertGreaterEqual(sub.settled_deal, 7001)   # the fake backend numbers balance deals higher than trades
        res = [x for x in settle_fees(actor=self.staff) if x.subscription == sub][0]
        self.assertEqual((res.net_profit, res.fee), (Decimal("0"), Decimal("0")))
        self.f1.acc.refresh_from_db()
        self.assertEqual(self.f1.acc.last_balance, 1000.0)
