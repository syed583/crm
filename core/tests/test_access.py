"""Least privilege, login history and blocked countries."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client, Declaration
from clients.services import AccountRuleError, open_account
from clients.tests import make_owner
from core.access import allowed, set_blocked_countries
from core.models import ensure_roles
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

PASSWORD = "Very-strong-pass-123"


def staff(role):
    ensure_roles()
    user = get_user_model().objects.create_user(role.lower(), password=PASSWORD, is_staff=True)
    user.groups.add(Group.objects.get(name=role))
    return user


@override_settings(CRM_MT5_FAKE="1")
class AccessTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        user = get_user_model().objects.create_user("amy@x.io", password=PASSWORD, email="amy@x.io")
        self.amy = Client.objects.create(user=user, country="India", kyc_status="pending")

    def test_only_the_right_roles(self):
        sales, compliance = staff("Sales"), staff("Compliance")
        self.assertEqual([allowed(sales, w) for w in ("kyc", "documents", "open_account", "password")], [False] * 4)
        url = reverse("staff_client_detail", args=[self.amy.pk])
        self.client.force_login(sales)
        r = self.client.post(url, {"action": "review_kyc", "kyc-decision": "approve"}, follow=True)
        self.assertContains(r, "Your role cannot do this")
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "pending")
        Declaration.objects.create(client=self.amy, occupation="x", source_of_funds="salary", annual_income="under_25k", experience="none", tax_country="India")
        self.client.force_login(compliance)
        self.client.post(url, {"action": "review_kyc", "kyc-decision": "approve"})
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "approved")
        support = staff("Support")
        self.assertEqual((allowed(support, "password"), allowed(support, "kyc")), (True, False))
        self.client.force_login(support)
        self.assertEqual(self.client.get(reverse("login_history")).status_code, 302)

    def test_login_history(self):
        self.client.post(reverse("login"), {"username": "amy@x.io", "password": "wrong"}, REMOTE_ADDR="203.0.113.5")
        self.client.post(reverse("login"), {"username": "my-secret-password", "password": "x"}, REMOTE_ADDR="203.0.113.6")
        self.client.post(reverse("login"), {"username": "amy@x.io", "password": PASSWORD}, REMOTE_ADDR="203.0.113.7")
        self.assertEqual(AuditLog.objects.filter(action="login_failed").count(), 2)
        self.assertFalse(AuditLog.objects.filter(detail__icontains="my-secret-password").exists())
        owner = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))
        self.client.logout()
        self.client.post(reverse("login"), {"username": "boss", "password": PASSWORD}, REMOTE_ADDR="198.51.100.1")
        self.assertTrue(AuditLog.objects.filter(action="staff_login", actor=owner).exists())
        self.client.force_login(owner)
        page = self.client.get(reverse("login_history"))
        for text in ("203.0.113.5", "203.0.113.7", "198.51.100.1", "wrong password"):
            self.assertContains(page, text)
        self.assertNotContains(self.client.get(reverse("login_history") + "?show=failed"), "198.51.100.1")

    def test_blocked_country(self):
        owner = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))
        self.client.force_login(owner)
        self.client.post(reverse("country_access"), {"country": ["India", "Nowhere"]})
        self.client.logout()
        r = self.client.post(reverse("register"), {"first_name": "A", "last_name": "B", "email": "n@x.io", "dial_code": "+91", "phone": "9811111111",
                                                   "country": "India", "date_of_birth": "1990-01-01", "password1": PASSWORD, "password2": PASSWORD, "accept_terms": "on"})
        self.assertContains(r, "residents of India")
        self.amy.kyc_status = "approved"
        self.amy.save()
        with self.assertRaisesMessage(AccountRuleError, "residents of India"):
            open_account(self.amy, self.m, self.lev, "live")
        set_blocked_countries([])
        open_account(self.amy, self.m, self.lev, "live")
