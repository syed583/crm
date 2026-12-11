"""Super admin (Owner) and Admin roles; login history with the IP address's country; one demo account per client."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client, log
from clients.tests import make_owner
from core import ipcountry
from core.models import ensure_roles, has_role, user_roles

User = get_user_model()


def staff(name, role):
    ensure_roles()
    u = User.objects.create_user(name, password="s" * 12, is_staff=True)
    u.groups.add(Group.objects.get(name=role))
    return u


@override_settings(CRM_REQUIRE_2FA=False, CRM_MT5_FAKE="1")
class AdminRoleTests(TestCase):
    def test_an_admin_does_every_role_but_not_the_owner_settings(self):
        admin = staff("ada", "Admin")
        self.assertEqual(user_roles(admin), {"Admin", "Compliance", "Finance", "Sales", "Support"})
        self.assertFalse(has_role(admin, "Owner"))
        self.client.force_login(admin)
        self.assertEqual(self.client.get(reverse("staff_wallets")).status_code, 200)            # Finance work
        self.assertEqual(self.client.get(reverse("staff_tickets")).status_code, 200)            # Support work
        self.assertNotEqual(self.client.get(reverse("settings_general")).status_code, 200)      # Owner only
        self.assertNotEqual(self.client.get(reverse("staff_users")).status_code, 200)           # Owner only
        self.assertContains(self.client.get(reverse("dashboard")), '<div class="who-role">Admin</div>')

    def test_the_owner_is_the_super_admin_and_can_give_the_admin_role(self):
        owner = make_owner(User.objects.create_user("boss", password="s" * 12, is_staff=True))
        sam = staff("sam", "Sales")
        self.client.force_login(owner)
        r = self.client.get(reverse("staff_users"))
        self.assertContains(r, "Super admin (Owner)")
        self.assertContains(r, "Admin (all work, no owner settings)")
        self.assertContains(self.client.get(reverse("dashboard")), '<div class="who-role">Super admin</div>')
        self.client.post(reverse("staff_users"), {"action": "roles", "user_id": sam.pk, "roles": ["Admin"], "active": "on"})
        self.assertIn("Finance", user_roles(sam))

    def test_a_sales_person_does_not_get_admin_work(self):
        sam = staff("sam", "Sales")
        self.client.force_login(sam)
        self.assertNotEqual(self.client.get(reverse("staff_wallets")).status_code, 200)


@override_settings(CRM_REQUIRE_2FA=False, CRM_MT5_FAKE="1")
class LoginCountryTests(TestCase):
    def test_country_of_an_ip_address(self):
        self.assertEqual(ipcountry.country_code("8.8.8.8"), "US")
        self.assertEqual(ipcountry.country_code("86.98.53.196"), "AE")
        self.assertEqual(ipcountry.country_code("192.168.1.5"), "LAN")
        self.assertEqual(ipcountry.country_code("nonsense"), "")
        self.assertEqual(ipcountry.describe("8.8.8.8")["name"], "United States")
        self.assertEqual(ipcountry.flag("IN"), "\U0001F1EE\U0001F1F3")

    def test_login_history_shows_staff_and_client_logins_with_their_country(self):
        owner = make_owner(User.objects.create_user("boss", password="s" * 12, is_staff=True))
        self.client.force_login(owner)                          # logged in first, so the login below is the newest one
        u = User.objects.create_user("cli", password="p" * 12, email="c@x.io", first_name="Cara")
        c = Client.objects.create(user=u, country="IN")
        a = log("client_login", actor=u, client=c, detail="Chrome")
        AuditLog.objects.filter(pk=a.pk).update(ip="86.98.53.196")
        b = log("staff_login", actor=owner, detail="Edge")
        AuditLog.objects.filter(pk=b.pk).update(ip="8.8.8.8")
        r = self.client.get(reverse("login_history"))
        self.assertContains(r, "United Arab Emirates")
        self.assertContains(r, "United States")
        self.assertContains(r, "IP Geolocation by DB-IP")
        r = self.client.get(reverse("login_history"), {"country": "AE"})
        self.assertEqual([x.pk for x in r.context["rows"]], [a.pk])
        r = self.client.get(reverse("staff_users"))
        self.assertContains(r, "Last login")
        self.assertContains(r, "8.8.8.8")
