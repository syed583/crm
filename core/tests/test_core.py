from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.tests import make_owner
from core import totp
from core.models import Setting, TwoFactor

User = get_user_model()


class TotpTests(TestCase):
    def test_codes_verify_once(self):
        secret = totp.new_secret()
        code = totp._code(secret, totp.current_counter())
        counter = totp.verify(secret, code)
        self.assertIsNotNone(counter)
        self.assertIsNone(totp.verify(secret, code, last_counter=counter))  # replay refused
        self.assertIsNone(totp.verify(secret, "000000") if code != "000000" else None)
        self.assertIn("otpauth://totp/", totp.otpauth_url(secret, "alice", "Forex CRM"))
        self.assertIn("<svg", totp.qr_svg("otpauth://x"))


@override_settings(CRM_REQUIRE_2FA=True)
class TwoFactorFlowTests(TestCase):
    def test_staff_forced_to_set_up_then_verify(self):
        staff = make_owner(User.objects.create_user("staff", password="s" * 12, is_staff=True))
        self.client.force_login(staff)
        r = self.client.get(reverse("dashboard"))
        self.assertRedirects(r, reverse("twofactor_setup") + "?required=1", fetch_redirect_response=False)
        r = self.client.get(reverse("twofactor_setup"))
        self.assertContains(r, "Turn on")
        tf = TwoFactor.objects.get(user=staff)
        r = self.client.post(reverse("twofactor_setup"), {"code": "123456"})
        self.assertContains(r, "did not match")
        code = totp._code(tf.secret, totp.current_counter())
        r = self.client.post(reverse("twofactor_setup"), {"code": code}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        # new session must verify
        self.client.logout(); self.client.force_login(staff)
        r = self.client.get(reverse("dashboard"))
        self.assertRedirects(r, reverse("twofactor_verify"), fetch_redirect_response=False)
        tf.refresh_from_db()
        code2 = totp._code(tf.secret, totp.current_counter() + 1)  # next period, within window
        r = self.client.post(reverse("twofactor_verify"), {"code": code2}, follow=True)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_background_badge_check_never_becomes_the_page_after_the_code(self):
        staff = make_owner(User.objects.create_user("staff2", password="s" * 12, is_staff=True))
        tf = TwoFactor.objects.create(user=staff, secret=totp.new_secret())
        from django.utils import timezone
        tf.confirmed_at = timezone.now(); tf.save()
        self.client.force_login(staff)
        target = reverse("staff_clients")
        self.assertRedirects(self.client.get(target), reverse("twofactor_verify"), fetch_redirect_response=False)
        # the support badge asks every 20 seconds while the code page is open
        r = self.client.get(reverse("support_waiting"), headers={"Sec-Fetch-Dest": "empty"})
        self.assertEqual(r.status_code, 401)
        r = self.client.get(reverse("support_waiting"))           # .json address, even without the browser header
        self.assertEqual(r.status_code, 401)
        code = totp._code(tf.secret, totp.current_counter())
        r = self.client.post(reverse("twofactor_verify"), {"code": code})
        self.assertRedirects(r, target, fetch_redirect_response=False)  # the page the person opened, not waiting.json

    def test_a_saved_json_address_is_ignored_after_the_code(self):
        staff = make_owner(User.objects.create_user("staff3", password="s" * 12, is_staff=True))
        tf = TwoFactor.objects.create(user=staff, secret=totp.new_secret())
        from django.utils import timezone
        tf.confirmed_at = timezone.now(); tf.save()
        self.client.force_login(staff)
        session = self.client.session
        session["otp_next"] = "/support/staff/waiting.json"     # left by the old code in a session that is still open
        session.save()
        code = totp._code(tf.secret, totp.current_counter())
        r = self.client.post(reverse("twofactor_verify"), {"code": code})
        self.assertRedirects(r, reverse("post_login"), fetch_redirect_response=False)

    def test_client_free_until_password_reveal(self):
        u = User.objects.create_user("alice", password="p" * 12)
        from clients.models import Client
        Client.objects.create(user=u, country="AE")
        self.client.login(username="alice", password="p" * 12)
        self.assertEqual(self.client.get(reverse("client_home")).status_code, 200)


class SettingsTests(TestCase):
    def test_owner_settings_and_users(self):
        owner = make_owner(User.objects.create_user("owner", password="o" * 12, is_staff=True))
        self.client.force_login(owner)
        r = self.client.post(reverse("settings_general"), {"company_name": "Acme FX", "brand_colour": "#112233", "lead_api_key": "abc",
                                                           "kyc_retention_years": "7", "kyc_expiry_alert_days": "45"}, follow=True)
        self.assertEqual(Setting.get("company_name"), "Acme FX")
        self.assertContains(r, "Acme FX")  # branding in the nav
        r = self.client.post(reverse("staff_users"), {"action": "create", "username": "sam", "role": "Sales"}, follow=True)
        self.assertContains(r, "Temporary password for sam")
        sam = User.objects.get(username="sam")
        self.assertTrue(sam.is_staff)
        self.assertEqual(set(sam.groups.values_list("name", flat=True)), {"Sales"})
        self.client.post(reverse("staff_users"), {"action": "roles", "user_id": sam.pk, "roles": ["Sales", "Support"], "active": "on"})
        self.assertEqual(set(sam.groups.values_list("name", flat=True)), {"Sales", "Support"})
        # sales cannot see settings or money approvals
        self.client.force_login(sam)
        self.assertEqual(self.client.get(reverse("settings_general")).status_code, 302)
        self.assertEqual(self.client.get(reverse("staff_mt5_check")).status_code, 302)
        self.assertEqual(self.client.get(reverse("reports")).status_code, 200)
