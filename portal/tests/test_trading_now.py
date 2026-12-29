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
