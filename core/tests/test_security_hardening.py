"""Holes found in the security check of the CRM (hardening): each test fails without its fix.
1. the client list download must not run a client's text as a spreadsheet formula, and only Owner and Admin may download it;
2. Django's /admin/ opens only for the Owner;
3. a production start with staff 2FA switched off is reported."""

import csv
import io

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client
from clients.tests import make_owner
from core.models import ensure_roles

U = get_user_model()


def staff_with(role, name):
    ensure_roles()
    user = U.objects.create_user(name, password="s" * 12, is_staff=True)
    user.groups.add(Group.objects.get(name=role))
    return user


@override_settings(CRM_MT5_FAKE="1")
class ClientDownloadTests(TestCase):
    def person(self, name, first):
        user = U.objects.create_user(name, password="p" * 12, first_name=first, last_name="Test", email=f"{name}@x.io")
        return Client.objects.create(user=user, country="India", kyc_status="approved", phone="+919876543210")

    def test_a_name_that_looks_like_a_formula_is_written_as_text(self):
        self.person("evil", "=HYPERLINK(\"http://x.example\",\"click\")")
        self.client.force_login(make_owner(U.objects.create_user("boss", password="s" * 12, is_staff=True)))
        r = self.client.get(reverse("staff_clients"), {"export": "1"})
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        self.assertTrue(all(not cell.startswith("=") for row in rows for cell in row))
        self.assertTrue(any(row[1].startswith("'=HYPERLINK") for row in rows[1:]))

    def test_sales_and_support_cannot_download_the_list_but_owner_and_admin_can(self):
        self.person("anna", "Anna")
        url = reverse("staff_clients")
        for role in ("Sales", "Support", "Finance", "Compliance"):
            self.client.force_login(staff_with(role, f"u_{role}"))
            r = self.client.get(url, {"export": "1"})
            self.assertFalse(r.get("Content-Type", "").startswith("text/csv"), role)
            self.assertFalse(AuditLog.objects.filter(action="clients_exported", actor__username=f"u_{role}").exists(), role)
        for role in ("Owner", "Admin"):
            self.client.force_login(staff_with(role, f"u_{role}"))
            self.assertTrue(self.client.get(url, {"export": "1"})["Content-Type"].startswith("text/csv"), role)

    def test_sales_still_sees_the_page_itself(self):
        self.client.force_login(staff_with("Sales", "seller"))
        self.assertEqual(self.client.get(reverse("staff_clients")).status_code, 200)


class AdminSiteTests(TestCase):
    def test_django_admin_opens_for_the_owner_only(self):
        for role in ("Admin", "Sales", "Support", "Finance"):
            user = staff_with(role, f"a_{role}")
            user.is_superuser = False
            user.save()
            self.client.force_login(user)
            r = self.client.get("/admin/")
            self.assertEqual(r.status_code, 302, role)                       # sent to the admin login: not let in
            self.assertIn("/admin/login/", r["Location"], role)
        owner = U.objects.create_superuser("root", password="s" * 12)
        self.client.force_login(owner)
        self.assertEqual(self.client.get("/admin/").status_code, 200)


class TwoFactorCheckTests(TestCase):
    def test_a_production_start_without_staff_2fa_is_reported(self):
        from core.checks import staff_2fa_check
        with override_settings(DEBUG=False, CRM_REQUIRE_2FA=False):
            self.assertEqual([m.id for m in staff_2fa_check(None)], ["core.W001"])
        with override_settings(DEBUG=False, CRM_REQUIRE_2FA=True):
            self.assertEqual(staff_2fa_check(None), [])
        with override_settings(DEBUG=True, CRM_REQUIRE_2FA=False):
            self.assertEqual(staff_2fa_check(None), [])
