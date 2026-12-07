from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import open_account
from clients.tests import make_owner
from core.models import Setting
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class WebTerminalTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        lev = LeverageOption.objects.create(value=100)
        m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        m.kind, m.open_for_new_accounts = "live", True
        m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("tom", password="p" * 12, first_name="Tom", email="t@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.acc, _ = open_account(self.c, m, lev, "live", actor=self.staff)

    def test_not_set_up_then_embedded(self):
        self.client.force_login(self.c.user)
        r = self.client.get(reverse("client_terminal"))
        self.assertContains(r, "not set up yet")
        self.assertNotContains(r, "<iframe")
        Setting.set("webterminal_url", "https://trade.example.com/terminal")
        r = self.client.get(reverse("client_terminal"), {"login": self.acc.login})
        self.assertContains(r, f'<iframe src="https://trade.example.com/terminal?login={self.acc.login}"')
        self.assertContains(r, str(self.acc.login))
        self.assertContains(self.client.get(reverse("client_home")), f"?login={self.acc.login}")

    def test_only_https_addresses_are_saved_or_shown(self):
        self.client.force_login(self.staff)
        r = self.client.post(reverse("settings_general"), {"webterminal_url": "javascript:alert(1)"}, follow=True)
        self.assertContains(r, "must start with https://")
        self.assertEqual(Setting.get("webterminal_url"), "")
        Setting.set("webterminal_url", "http://insecure.example.com")
        self.client.force_login(self.c.user)
        self.assertNotContains(self.client.get(reverse("client_terminal")), "<iframe")

    def test_another_clients_login_is_not_selected(self):
        Setting.set("webterminal_url", "https://trade.example.com/terminal")
        u = get_user_model().objects.create_user("uma", password="p" * 12, first_name="Uma", email="u@x.io")
        Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.client.force_login(u)
        r = self.client.get(reverse("client_terminal"), {"login": self.acc.login})
        self.assertContains(r, "Open an account first")
        self.assertNotContains(r, str(self.acc.login))
