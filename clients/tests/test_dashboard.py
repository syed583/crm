"""The client Dashboard: the page, the Real / Demo switch, today's result and the balance history rebuilt from MT5 deals."""

import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import views_dashboard
from clients.models import Client, TradingAccount
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import MT5Group

User = get_user_model()


def deal(ticket, ago_seconds, action, profit, commission=0.0):
    return DealInfo(ticket=ticket, time=int(time.time() - ago_seconds), action=action, entry=1 if action in (0, 1) else 0, symbol="EURUSD" if action in (0, 1) else "",
                    volume_lots=0.1, price=1.1, profit=profit, swap=0.0, commission=commission, comment="")


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class DashboardTests(TestCase):
    def setUp(self):
        cache.clear()
        u = User.objects.create_user("dash", password="p" * 12, email="d@x.io", first_name="Dee")
        self.c = Client.objects.create(user=u, country="India", kyc_status="approved")
        group = MT5Group.objects.create(name="real\\dash", currency="USD")
        day = 86400
        # 1000 deposited 10 days ago, +200 closed trade 3 days ago, -50 closed trade 1 hour ago, 500 of practice money
        _FAKE_ACCOUNTS[770001] = {"name": "x", "email": "", "group": group.name, "leverage": 100, "balance": 1150.0, "credit": 0.0,
                                  "deals": [deal(1, 10 * day, 2, 1000.0), deal(2, 3 * day, 0, 200.0), deal(3, 3600, 1, -50.0)]}
        _FAKE_ACCOUNTS[770002] = {"name": "x", "email": "", "group": group.name, "leverage": 100, "balance": 500.0, "credit": 0.0, "deals": [deal(4, 2 * day, 2, 500.0)]}
        TradingAccount.objects.create(client=self.c, login=770001, group=group, kind="live", leverage=100, backend="fake")
        TradingAccount.objects.create(client=self.c, login=770002, group=group, kind="demo", leverage=100, backend="fake")
        self.client.force_login(u)

    def test_the_page_is_called_dashboard_and_has_the_new_blocks(self):
        r = self.client.get(reverse("client_home"))
        for text in ('<h1>Dashboard</h1>', 'id="dash"', "All accounts", "Performance", "Quick actions", 'data-kind="real"', 'data-kind="demo"'):
            self.assertContains(r, text)
        self.assertContains(r, ">Dashboard</a>")
        self.assertNotContains(r, ">Overview</a>")

    def test_the_real_switch_is_the_start_when_there_is_a_real_account(self):
        r = self.client.get(reverse("client_home"))
        self.assertEqual(r.context["default_kind"], "real")

    def test_a_client_with_only_a_demo_account_starts_on_demo(self):
        TradingAccount.objects.filter(kind="live").delete()
        r = self.client.get(reverse("client_home"))
        self.assertEqual(r.context["default_kind"], "demo")

    def test_the_history_is_rebuilt_from_the_deals_and_ends_at_the_balance_now(self):
        d = self.client.get(reverse("client_dashboard_json"), {"kind": "real", "range": "1m"}).json()
        values = [v for _t, v in d["series"]]
        self.assertEqual(values[-1], 1150.0)
        self.assertEqual(values[0], 0.0)                       # before the deposit
        self.assertIn(1000.0, values)                          # after the deposit, before the trades
        self.assertIn(1200.0, values)                          # after the +200 trade, before the -50 one

    def test_today_counts_only_closed_trades_not_deposits(self):
        d = self.client.get(reverse("client_dashboard_json"), {"kind": "real", "range": "1d"}).json()
        self.assertEqual(len(d["series"]), 25)
        with mock.patch.object(views_dashboard.timezone, "localtime") as lt:         # "today" starts an hour before the -50 trade
            lt.return_value = mock.Mock(replace=lambda **k: mock.Mock(timestamp=lambda: time.time() - 7200))
            cache.clear()
            d = self.client.get(reverse("client_dashboard_json"), {"kind": "real", "range": "1d"}).json()
        self.assertEqual(d["today"], -50.0)
        self.assertAlmostEqual(d["today_pct"], round(100 * -50 / 1200, 2))

    def test_demo_and_real_are_never_mixed(self):
        d = self.client.get(reverse("client_dashboard_json"), {"kind": "demo", "range": "1w"}).json()
        self.assertEqual(d["series"][-1][1], 500.0)
        self.assertEqual(d["counts"], {"real": 1, "demo": 1})

    def test_a_kind_without_accounts_is_an_empty_chart_not_an_error(self):
        TradingAccount.objects.filter(kind="demo").delete()
        d = self.client.get(reverse("client_dashboard_json"), {"kind": "demo"}).json()
        self.assertEqual(d["series"], [])
        self.assertEqual(d["error"], "")

    def test_a_bad_range_falls_back_and_another_client_sees_nothing_of_it(self):
        self.assertEqual(self.client.get(reverse("client_dashboard_json"), {"range": "nonsense"}).json()["range"], "1w")
        other = User.objects.create_user("other", password="p" * 12, email="o@x.io")
        Client.objects.create(user=other, country="India", kyc_status="approved")
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("client_dashboard_json"), {"kind": "real"}).json()["series"], [])

    def test_staff_and_visitors_cannot_read_it(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("client_dashboard_json")).status_code, 302)
        staff = User.objects.create_user("st", password="p" * 12, is_staff=True)
        self.client.force_login(staff)
        self.assertNotEqual(self.client.get(reverse("client_dashboard_json")).status_code, 200)

    def test_series_for_takes_later_money_moves_back(self):
        ds = {1: [deal(1, 100, 2, 50.0), deal(2, 10, 0, 5.0, commission=-1.0)]}
        now = int(time.time())
        self.assertEqual(views_dashboard.series_for({1: 54.0}, ds, [now - 200, now - 50, now]), [0.0, 50.0, 54.0])

    def test_the_events_tab_shows_the_tradingview_calendar_for_clients_only(self):
        r = self.client.get(reverse("client_events"))
        self.assertContains(r, "embed-widget-events.js")
        self.assertContains(r, "utm_campaign=events")
        self.assertContains(r, "data-live-off")                                 # the page's own refresh must not redraw the widget
        self.assertContains(self.client.get(reverse("client_home")), reverse("client_events"))     # the menu has it
        self.client.logout()
        self.assertEqual(self.client.get(reverse("client_events")).status_code, 302)
        staff = User.objects.create_user("st2", password="p" * 12, is_staff=True)
        self.client.force_login(staff)
        self.assertNotEqual(self.client.get(reverse("client_events")).status_code, 200)
