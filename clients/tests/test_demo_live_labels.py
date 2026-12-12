"""Demo and live accounts are told apart everywhere: a DEMO or LIVE badge, and the demo server name when one is set."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import open_account
from core.models import Setting
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1", CRM_MT5_SERVER_NAME="STGlobalMarkets-Server", CRM_MT5_DEMO_SERVER_NAME="")
class DemoLiveLabelTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        lev = LeverageOption.objects.create(value=100)
        names = [g["name"] for g in SAMPLE["groups"]]
        live = GroupMapping.objects.get(group__name=names[0])
        demo = GroupMapping.objects.get(group__name=names[1])
        GroupMapping.objects.filter(pk=live.pk).update(kind="live", open_for_new_accounts=True)
        GroupMapping.objects.filter(pk=demo.pk).update(kind="demo", open_for_new_accounts=True)
        live.refresh_from_db(); demo.refresh_from_db()
        u = get_user_model().objects.create_user("tina", password="p" * 12, email="t@x.io", first_name="Tina")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        Setting.set("demo_cleanup", "off")                     # these tests need the demo account to stay next to the live one
        self.demo, _ = open_account(self.c, demo, lev, "demo")
        self.live, _ = open_account(self.c, live, lev, "live")
        Setting.set("webterminal_url", "https://web.example.test/terminal")
        self.client.force_login(u)

    def test_badges_on_the_accounts_page_and_the_terminal(self):
        r = self.client.get(reverse("client_home"))
        self.assertContains(r, "DEMO &middot; practice money")
        self.assertContains(r, "LIVE &middot; real money")
        r = self.client.get(reverse("client_terminal"), {"login": self.demo.login})
        self.assertContains(r, "DEMO (practice money)")
        self.assertContains(r, "LIVE (real money)")
        self.assertContains(r, 'Demo server <code id="term-server">STGlobalMarkets-Server</code>')   # same real server while there is no other
        r = self.client.get(reverse("client_terminal"), {"login": self.live.login})
        self.assertContains(r, 'Live server <code id="term-server">STGlobalMarkets-Server</code>')

    @override_settings(CRM_MT5_DEMO_SERVER_NAME="STGlobalMarkets-Demo")
    def test_a_demo_server_name_shows_only_for_demo_accounts(self):
        self.assertEqual(self.demo.server_name, "STGlobalMarkets-Demo")
        self.assertEqual(self.live.server_name, "STGlobalMarkets-Server")
        r = self.client.get(reverse("client_terminal"), {"login": self.demo.login})
        self.assertContains(r, 'Demo server <code id="term-server">STGlobalMarkets-Demo</code>')
        r = self.client.get(reverse("client_terminal"), {"login": self.live.login})
        self.assertContains(r, 'Live server <code id="term-server">STGlobalMarkets-Server</code>')
        r = self.client.get(reverse("client_account_detail", args=[self.demo.pk]))
        self.assertContains(r, "demo server <code>STGlobalMarkets-Demo</code>")
        r = self.client.get(reverse("client_account_detail", args=[self.live.pk]))
        self.assertContains(r, "live server <code>STGlobalMarkets-Server</code>")
