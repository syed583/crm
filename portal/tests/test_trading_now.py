"""Trading now: every MT5 user with an open trade shows, in the CRM or not."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, _FAKE_POSITIONS, PositionInfo
from mt5.models import GroupMapping
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class TradingNowTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.group = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"]).group.name
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        _FAKE_ACCOUNTS[777001] = {"name": "Outside Trader", "email": "o@x.io", "group": self.group, "leverage": 100, "balance": 1000.0, "credit": 0.0, "deals": []}
        _FAKE_POSITIONS[777001] = [PositionInfo(ticket=9, symbol="EURUSD", side="buy", volume_lots=1.0, price_open=1.1, price_current=1.12,
                                                profit=200.0, swap=0, opened_at=0, login=777001)]

    def tearDown(self):
        _FAKE_ACCOUNTS.pop(777001, None)
        _FAKE_POSITIONS.clear()

    def test_page_and_feed_show_a_trader_who_is_not_in_the_crm(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse("trading_now"))
        self.assertContains(page, "Users trading now")
        self.assertContains(page, "Import into the CRM")          # the owner gets the way to bring them in
        d = self.client.get(reverse("live_pnl_json"), {"scope": "all"}).json()
        row = next(r for r in d["rows"] if r["login"] == 777001)
        self.assertEqual((row["in_crm"], row["positions"]), (False, 1))
        self.assertEqual(row["client"], "Outside Trader")

    def test_menu_and_clients_page_link_to_it(self):
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_clients")), reverse("trading_now"))

    def test_login_is_needed(self):
        self.assertEqual(self.client.get(reverse("trading_now")).status_code, 302)


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class TradingNowAdminOnlyTests(TestCase):
    def test_a_client_cannot_open_it_or_its_feed(self):
        from clients.models import Client
        u = get_user_model().objects.create_user("plain", password="p" * 12, first_name="Plain")
        Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.client.force_login(u)
        for name in ("trading_now", "live_pnl_json"):
            r = self.client.get(reverse(name))
            self.assertIn(r.status_code, (302, 403), name)
            self.assertNotContains(r, "Users trading now", status_code=r.status_code)


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class TradingNowDisableTests(TestCase):
    """Disable / Enable: new trading on MT5 and the client's CRM login, owner only, audited; positions are never touched."""

    def setUp(self):
        from clients.models import Client
        from clients.services import open_account
        from mt5.models import LeverageOption
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True))
        u = get_user_model().objects.create_user("trader", password="p" * 12, first_name="Tara", email="t@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.acc, _ = open_account(self.c, self.m, self.lev, "live", actor=self.owner)
        _FAKE_POSITIONS[self.acc.login] = [PositionInfo(ticket=5, symbol="EURUSD", side="buy", volume_lots=1.0, price_open=1.1, price_current=1.11,
                                                        profit=10.0, swap=0, opened_at=0, login=self.acc.login)]

    def tearDown(self):
        _FAKE_POSITIONS.clear()

    def post(self, action, login=None):
        return self.client.post(reverse("trading_now_toggle"), {"login": login or self.acc.login, "action": action})

    def test_disable_and_enable(self):
        from clients.models import AuditLog
        self.client.force_login(self.owner)
        r = self.post("disable")
        self.assertEqual((r.status_code, r.json()["ok"]), (200, True))
        self.c.user.refresh_from_db()
        self.assertFalse(self.c.user.is_active)                                            # CRM login blocked
        self.assertEqual(_FAKE_ACCOUNTS[self.acc.login]["rights"] & 4, 4)                  # MT5: trade disabled
        self.assertEqual(len(_FAKE_POSITIONS[self.acc.login]), 1)                          # the open trade is not touched
        self.client.force_login(self.owner)
        feed = self.client.get(reverse("trading_now_json")).json()
        row = next(x for x in feed["rows"] if x["login"] == self.acc.login)
        self.assertEqual((row["mt5_trading"], row["crm_login"]), (False, False))
        self.assertTrue(AuditLog.objects.filter(action="trading_disabled", client=self.c).exists())
        self.post("enable")
        self.c.user.refresh_from_db()
        self.assertTrue(self.c.user.is_active)
        self.assertEqual(_FAKE_ACCOUNTS[self.acc.login]["rights"] & 4, 0)
        self.assertTrue(AuditLog.objects.filter(action="trading_enabled", client=self.c).exists())

    def test_a_trader_who_is_not_in_the_crm_can_be_stopped_on_mt5(self):
        _FAKE_ACCOUNTS[777003] = {"name": "Outside", "email": "", "group": self.m.group.name, "leverage": 100, "balance": 10.0, "credit": 0.0, "deals": []}
        self.addCleanup(_FAKE_ACCOUNTS.pop, 777003, None)
        self.client.force_login(self.owner)
        self.assertTrue(self.post("disable", 777003).json()["ok"])
        self.assertEqual(_FAKE_ACCOUNTS[777003]["rights"] & 4, 4)

    def test_unknown_login_coverage_group_and_staff_are_protected(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.post("disable", 123456789).status_code, 404)
        self.assertEqual(self.post("bogus").status_code, 400)
        self.m.kind = "coverage"
        self.m.save()
        self.assertEqual(self.post("disable").status_code, 400)
        self.assertEqual(_FAKE_ACCOUNTS[self.acc.login].get("rights", 355) & 4, 0)
        self.m.kind = "live"
        self.m.save()
        self.c.user.is_staff = True
        self.c.user.save()
        self.post("disable")
        self.c.user.refresh_from_db()
        self.assertTrue(self.c.user.is_active)                                              # a staff login is never blocked from here

    def test_only_the_owner_and_only_by_post(self):
        support = get_user_model().objects.create_user("sup", password="s" * 12, is_staff=True)
        self.client.force_login(support)
        self.assertIn(self.post("disable").status_code, (302, 403))
        self.assertEqual(_FAKE_ACCOUNTS[self.acc.login].get("rights", 355) & 4, 0)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("trading_now_toggle")).status_code, 405)
