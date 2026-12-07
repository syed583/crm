"""Where clients log in from is recorded and shown to staff; account pages name the tradable symbols."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption, MT5Group
from mt5.tests.test_importer import SAMPLE

PASSWORD = "Very-strong-pass-123"
CHROME = "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/140.0 Safari/537.36"


@override_settings(CRM_MT5_FAKE="1")
class IpAndSymbolTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        u = get_user_model().objects.create_user("amy@x.io", password=PASSWORD, email="amy@x.io", first_name="Amy")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.staff = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))

    def test_login_and_account_opening_are_shown_with_their_address(self):
        self.client.post(reverse("login"), {"username": "amy@x.io", "password": PASSWORD}, REMOTE_ADDR="203.0.113.7", HTTP_USER_AGENT=CHROME)
        visit = AuditLog.objects.get(action="client_login")
        self.assertEqual((visit.ip, visit.detail), ("203.0.113.7", "Chrome on Windows"))
        page = self.client.get(reverse("client_open_account", args=["live"]))
        self.assertContains(page, "<code>XAUUSD</code>")
        self.client.post(reverse("client_open_account", args=["live"]), {"mapping": self.m.pk, "leverage": self.lev.pk}, REMOTE_ADDR="203.0.113.8")
        account = self.c.accounts.get()
        self.assertContains(self.client.get(reverse("client_account_detail", args=[account.pk])), "Symbols on this account")
        self.assertTrue(MT5Group.objects.get(pk=account.group_id).symbols)

        self.client.force_login(self.staff)
        self.assertFalse(AuditLog.objects.filter(action="client_login", actor=self.staff).exists())
        detail = self.client.get(reverse("staff_client_detail", args=[self.c.pk]))
        for text in ("203.0.113.7", "203.0.113.8", "Chrome on Windows", f"Opened live account {account.login}"):
            self.assertContains(detail, text)
        self.assertContains(self.client.get(reverse("staff_clients")), "203.0.113.7")
        self.assertContains(self.client.get(reverse("staff_account_detail", args=[account.pk])), "203.0.113.8")
