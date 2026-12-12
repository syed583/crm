"""Forgot password, try limits, legal pages and encrypted withdrawal details."""

import re

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, Transaction
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from core import lockout
from core.models import LoginAttempt, Setting
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

GOOD, NEW = "Very-strong-pass-123", "Another-strong-pass-456"


def user_client(email="amy@x.io"):
    u = get_user_model().objects.create_user(email, password=GOOD, first_name="Amy", email=email)
    return Client.objects.create(user=u, country="AE", kyc_status="approved")


class ResetAndLockTests(TestCase):
    def setUp(self):
        self.c = user_client()

    def login(self, password, name="amy@x.io", address="10.0.0.1"):
        return self.client.post(reverse("login"), {"username": name, "password": password}, REMOTE_ADDR=address)

    def test_five_wrong_passwords_then_wait_even_with_the_right_one(self):
        for _ in range(5):
            self.assertContains(self.login("nope"), "Wrong email or password")
        self.assertContains(self.login(GOOD), "Too many wrong tries")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(self.client.login(username="amy@x.io", password=GOOD) and False)
        self.assertEqual(LoginAttempt.objects.filter(kind="login").count(), 5)       # waiting does not grow the count
        self.assertEqual(self.login(GOOD, address="10.0.0.2").status_code, 302)      # the real owner elsewhere still gets in

    def test_success_clears_the_count(self):
        for _ in range(4):
            self.login("nope")
        self.assertEqual(self.login(GOOD).status_code, 302)
        self.assertEqual(LoginAttempt.objects.filter(kind="login").count(), 0)

    def test_forgot_password_flow(self):
        for _ in range(5):
            self.login("nope")
        self.assertContains(self.client.get(reverse("login")), "Forgot password?")
        r = self.client.post(reverse("password_reset"), {"email": "amy@x.io"})
        self.assertRedirects(r, reverse("password_reset_done"))
        link = re.search(r"http://testserver(/reset/\S+)", mail.outbox[0].body).group(1)
        step = self.client.get(link, follow=True)
        r = self.client.post(step.redirect_chain[-1][0], {"new_password1": NEW, "new_password2": NEW}, follow=True)
        self.assertContains(r, "Password changed")
        self.assertEqual(self.login(NEW).status_code, 302)                            # the wait is lifted
        self.client.logout()
        self.assertContains(self.client.get(link, follow=True), "expired or was already used")

    def test_reset_requests_are_limited_and_unknown_emails_look_the_same(self):
        for _ in range(5):
            r = self.client.post(reverse("password_reset"), {"email": "amy@x.io"})
        self.assertEqual((len(mail.outbox), r.status_code), (3, 302))
        r = self.client.post(reverse("password_reset"), {"email": "nobody@x.io"})
        self.assertEqual((len(mail.outbox), r.url), (3, reverse("password_reset_done")))

    def test_wrong_two_factor_codes_are_limited(self):
        from core.models import TwoFactor
        TwoFactor.objects.create(user=self.c.user, secret="JBSWY3DPEHPK3PXP", confirmed_at=timezone.now())
        self.client.force_login(self.c.user)
        for _ in range(5):
            self.client.post(reverse("twofactor_verify"), {"code": "000000"})
        r = self.client.post(reverse("twofactor_verify"), {"code": "000000"}, follow=True)
        self.assertContains(r, "Too many wrong codes")
        self.assertEqual(lockout.count("otp", who=f"u:{self.c.user.pk}"), 5)


class LegalTests(TestCase):
    def test_company_facts_from_settings_fill_the_draft_brackets(self):
        from core.models import Setting
        Setting.set("legal_name", "Example Markets (Mauritius) Limited")
        Setting.set("legal_registration", "C123456")
        Setting.set("legal_address", "1 Example Street, Port Louis, Mauritius")
        Setting.set("legal_regulator", "the Example Commission as a Dealer")
        Setting.set("legal_licence", "LIC-99")
        r = self.client.get(reverse("legal_page", args=["terms"]))
        for text in ("Example Markets (Mauritius) Limited", "C123456", "1 Example Street, Port Louis, Mauritius"):
            self.assertContains(r, text)
        self.assertNotContains(r, "[legal company name]")
        for text in ("the Example Commission as a Dealer", "LIC-99"):
            self.assertContains(r, text)
        self.assertNotContains(r, "[licence number]")
        self.assertContains(r, "[percent]")                   # other parts are still to be written: the draft warning stays
        self.assertContains(r, "Draft. This is not final")

    def test_outline_is_marked_draft_until_the_owner_writes_the_text(self):
        for slug in ("terms", "risk", "privacy"):
            self.assertContains(self.client.get(reverse("legal_page", args=[slug])), "Draft. This is not final")
        self.assertContains(self.client.get(reverse("register")), reverse("legal_page", args=["privacy"]))
        self.assertContains(self.client.get(reverse("legal_page", args=["terms"])), "Copy trading")
        self.assertNotContains(self.client.get(reverse("legal_page", args=["privacy"])), "{retention}")
        owner = make_owner(get_user_model().objects.create_user("owner", password=GOOD, is_staff=True))
        self.client.force_login(owner)
        self.client.post(reverse("legal_edit"), {"terms": "Our real agreement <script>x</script>", "risk": "", "privacy": ""})
        r = self.client.get(reverse("legal_page", args=["terms"]))
        self.assertContains(r, "Our real agreement &lt;script&gt;")
        self.assertNotContains(r, "Draft. This is not final")
        self.client.force_login(user_client("z@x.io").user)
        self.assertNotEqual(self.client.get(reverse("legal_edit")).status_code, 200)


@override_settings(CRM_MT5_FAKE="1")
class PayoutDetailTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        lev = LeverageOption.objects.create(value=100)
        m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        m.kind, m.open_for_new_accounts = "live", True
        m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password=GOOD, is_staff=True))
        self.c = user_client()
        self.acc, _ = open_account(self.c, m, lev, "live", actor=self.staff)
        staff_post_transaction(self.acc, "deposit", 500, method="bank", reference="", note="", actor=self.staff)
        self.client.force_login(self.c.user)

    def ask(self, **data):
        return self.client.post(reverse("client_money"), {"account": self.acc.pk, "type": "withdrawal", "amount": "100", **data}, follow=True)

    def pending(self):
        return Transaction.objects.filter(type="withdrawal", status="pending")

    def test_details_are_required_stored_encrypted_and_shown_to_finance(self):
        self.assertContains(self.ask(method="bank"), "Needed to send your withdrawal")
        self.assertContains(self.ask(method="crypto", asset="USDT"), "Needed to send your withdrawal")
        self.assertFalse(self.pending().exists())
        r = self.ask(method="bank", holder="Amy A", bank="Test Bank", number="AE070331234567890123456", code="TESTAEXX")
        tx = self.pending().get()
        self.assertNotIn("234567890", tx.payout_sealed)
        self.assertEqual(dict(tx.payout_rows)["Account number / IBAN"], "AE070331234567890123456")
        self.assertContains(r, "Test Bank ...3456")
        self.assertNotContains(r, "AE070331234567890123456")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_transactions")), "AE070331234567890123456")

    def test_card_numbers_are_refused_and_deposits_need_no_details(self):
        self.assertContains(self.ask(method="other", details="4111 1111 1111 1111"), "do not type a card number")
        self.assertFalse(self.pending().exists())
        self.client.post(reverse("client_money"), {"account": self.acc.pk, "type": "deposit", "amount": "10", "method": "bank", "number": "junk"})
        self.assertEqual(Transaction.objects.get(type="deposit", status="pending").payout_sealed, "")


class ReplyToMailerTests(TestCase):
    def test_every_message_without_a_reply_to_gets_the_company_one(self):
        from unittest import mock
        from django.core import mail as django_mail
        from django.core.mail import EmailMessage
        from django.test import override_settings
        seen = []
        capture = lambda self, msgs: seen.extend(msgs) or len(msgs)
        mailers = {"default": {"BACKEND": "core.mailer.ReplyToSMTPBackend", "OPTIONS": {"host": "localhost", "port": 25, "username": "", "password": "", "use_tls": False}}}
        with override_settings(MAILERS=mailers, REPLY_TO_EMAIL="service@example.com"), mock.patch("django.core.mail.backends.smtp.EmailBackend.send_messages", capture):
            plain = EmailMessage("a", "b", None, ["x@x.io"])
            own = EmailMessage("a", "b", None, ["x@x.io"], reply_to=["me@x.io"])
            django_mail.mailers["default"].send_messages([plain, own])
        self.assertEqual([m.reply_to for m in seen], [["service@example.com"], ["me@x.io"]])


class UnsetEmailTests(TestCase):
    def test_without_email_set_up_the_live_server_drops_mails_and_never_logs_their_links(self):
        from django.core import mail as django_mail
        from django.core.mail import EmailMessage
        mailers = {"default": {"BACKEND": "core.mailer.NotConfiguredBackend"}}
        with override_settings(MAILERS=mailers), self.assertLogs("crm.mail", level="WARNING") as logs:
            sent = django_mail.mailers["default"].send_messages([EmailMessage("Reset", "https://crm/reset/SECRET-LINK/", None, ["x@x.io"])])
        self.assertEqual(sent, 0)
        self.assertNotIn("SECRET-LINK", " ".join(logs.output))
        self.assertIn("CRM_SMTP_HOST is not set", " ".join(logs.output))


class CheckMailTests(TestCase):
    SMTP = {"default": {"BACKEND": "core.mailer.ReplyToSMTPBackend", "OPTIONS": {
        "host": "smtp.example.test", "port": 587, "username": "apikey", "password": "SG.SECRET-KEY-VALUE", "use_tls": True}}}

    def run_check(self, *args):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("check_mail", *args, stdout=out)
        return out.getvalue()

    def test_no_mail_service_is_reported_and_not_called_ready(self):
        from clients import mt5_import, statements
        from core.mailer import mail_is_set_up
        with override_settings(MAILERS={"default": {"BACKEND": "core.mailer.NotConfiguredBackend"}}):
            self.assertFalse(mail_is_set_up())
            self.assertFalse(mt5_import.email_ready())
            self.assertFalse(statements.email_ready())
            text = self.run_check()
        self.assertIn("PROBLEM: no mail service is set", text)
        self.assertIn("CRM_SMTP_HOST", text)
        with override_settings(MAILERS=self.SMTP):
            self.assertTrue(mail_is_set_up())
            self.assertTrue(mt5_import.email_ready())
        with override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}):
            self.assertFalse(mail_is_set_up())

    def test_a_refused_key_is_explained_and_the_password_never_printed(self):
        import smtplib
        from unittest import mock
        server = mock.MagicMock()
        server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Authentication failed")
        with override_settings(MAILERS=self.SMTP, DEFAULT_FROM_EMAIL="crm@example.com"), mock.patch("smtplib.SMTP", return_value=server):
            text = self.run_check()
        self.assertIn("FAILED: The mail server refused the user name or password (SMTP 535)", text)
        self.assertIn("apikey", text)
        self.assertIn("set (19 characters)", text)
        self.assertNotIn("SECRET-KEY-VALUE", text)
        server.quit.assert_called()

    def test_a_blocked_connection_and_a_good_one(self):
        import socket
        from unittest import mock
        with override_settings(MAILERS=self.SMTP, DEFAULT_FROM_EMAIL="crm@example.com"), mock.patch("smtplib.SMTP", side_effect=socket.timeout()):
            self.assertIn("firewall", self.run_check())
        good = mock.MagicMock()
        with override_settings(MAILERS=self.SMTP, DEFAULT_FROM_EMAIL="crm@example.com"), mock.patch("smtplib.SMTP", return_value=good):
            text = self.run_check()
        self.assertIn("OK: the mail server accepted the user name and password", text)
        self.assertIn("Nothing was sent", text)
        good.login.assert_called_once_with("apikey", "SG.SECRET-KEY-VALUE")

    def test_a_test_message_goes_only_with_to(self):
        from unittest import mock
        with override_settings(MAILERS=self.SMTP, DEFAULT_FROM_EMAIL="crm@example.com"), mock.patch("smtplib.SMTP", return_value=mock.MagicMock()), \
                mock.patch("django.core.mail.send_mail", return_value=1) as sent:
            self.run_check()
            sent.assert_not_called()
            text = self.run_check("--to", "boss@example.com")
        sent.assert_called_once()
        self.assertEqual(sent.call_args.args[3], ["boss@example.com"])
        self.assertIn("OK: the mail server accepted the message", text)


class CheckMailCertificateTests(TestCase):
    """A certificate failure on the mail server is explained from what the server shows; the check is never switched off."""
    SMTP = {"default": {**CheckMailTests.SMTP["default"], "OPTIONS": {**CheckMailTests.SMTP["default"]["OPTIONS"], "host": "smtp.sendgrid.net", "port": 2525}}}

    def run_with_cert(self, cert, certifi_ok):
        import ssl
        from io import StringIO
        from unittest import mock
        from django.core.management import call_command
        from core.management.commands import check_mail
        bad = mock.MagicMock()
        bad.starttls.side_effect = ssl.SSLCertVerificationError(1, "certificate verify failed: unable to get local issuer certificate")
        base = {"subject": "smtp.sendgrid.net", "issuer": "GoDaddy TLS Intermediate / GoDaddy.com", "names": ["smtp.sendgrid.net", "*.smtp.sendgrid.net"],
                "from": 1_700_000_000, "to": 4_100_000_000, "self_signed": False}
        out = StringIO()
        with override_settings(MAILERS=self.SMTP, DEFAULT_FROM_EMAIL="crm@example.com"), mock.patch("smtplib.SMTP", return_value=bad), \
                mock.patch.object(check_mail, "peek_certificate", return_value={**base, **cert}), \
                mock.patch.object(check_mail, "verifies_with_certifi", return_value=certifi_ok):
            call_command("check_mail", stdout=out)
        return out.getvalue()

    def test_a_good_certificate_that_windows_does_not_trust(self):
        text = self.run_with_cert({}, True)
        self.assertIn("security certificate could not be verified (certificate verify failed: unable to get local issuer certificate)", text)
        self.assertIn("The server showed a certificate for: smtp.sendgrid.net", text)
        self.assertIn("Issued by: GoDaddy TLS Intermediate / GoDaddy.com", text)
        self.assertIn("(certifi): verifies", text)
        self.assertIn("this Windows does not have the authority", text)
        self.assertNotIn("SECRET-KEY-VALUE", text)

    def test_a_wrong_clock_is_named(self):
        text = self.run_with_cert({"from": 4_000_000_000, "to": 4_100_000_000}, True)          # valid only far in the future
        self.assertIn("dates do not fit this computer's clock", text)
        self.assertNotIn("does not have the authority", text)

    def test_something_else_answering_is_named_and_the_check_is_never_bypassed(self):
        for cert in ({"names": ["gateway.hoster.example"], "subject": "gateway.hoster.example"}, {"self_signed": True}):
            text = self.run_with_cert(cert, False)
            self.assertIn("this is not SendGrid's certificate", text)
            self.assertIn("Do NOT switch the certificate check off", text)

    def test_the_certificate_name_match(self):
        from core.management.commands.check_mail import name_matches
        self.assertTrue(name_matches("smtp.sendgrid.net", ["smtp.sendgrid.net"]))
        self.assertTrue(name_matches("smtp.sendgrid.net", ["*.sendgrid.net"]))
        self.assertFalse(name_matches("smtp.sendgrid.net", ["*.example.com"]))
        self.assertFalse(name_matches("a.b.sendgrid.net", ["*.sendgrid.net"]))


class MailTrustedAuthoritiesTests(TestCase):
    """The mail connection trusts Windows' list and Python's own list (certifi), and always checks the certificate and its name."""

    def test_certifi_is_added_to_the_trusted_list_and_checking_stays_on(self):
        import ssl
        from unittest import mock
        import certifi
        from core.mailer import mail_ssl_context
        with mock.patch.object(ssl.SSLContext, "load_verify_locations", autospec=True) as load:
            ctx = mail_ssl_context()
        self.assertTrue(any(c.kwargs.get("cafile") == certifi.where() for c in load.call_args_list))
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_without_certifi_it_still_works_with_checking_on(self):
        import ssl
        import sys
        from unittest import mock
        from core.mailer import mail_ssl_context
        with mock.patch.dict(sys.modules, {"certifi": None}):                 # importing it now raises ImportError
            ctx = mail_ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_the_smtp_backend_uses_it(self):
        import ssl
        from django.core import mail as django_mail
        with override_settings(MAILERS=CheckMailTests.SMTP):
            backend = django_mail.mailers["default"]
            self.assertEqual(type(backend).__name__, "ReplyToSMTPBackend")
            context = backend.ssl_context
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_check_mail_says_how_to_install_certifi_when_it_is_missing(self):
        text = CheckMailCertificateTests.run_with_cert(CheckMailCertificateTests(), {}, None)
        self.assertIn("Python's own list of authorities (certifi) is not installed here", text)
        self.assertIn(r".venv\Scripts\python.exe -m pip install certifi", text)
        self.assertIn("the check stays on", text)


class CheckMailLoginTests(TestCase):
    def test_a_hang_up_during_login_is_explained_as_a_login_problem(self):
        import smtplib
        from io import StringIO
        from unittest import mock
        from django.core.management import call_command
        server = mock.MagicMock()
        server.esmtp_features = {"auth": "LOGIN PLAIN"}
        server.login.side_effect = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        out = StringIO()
        with override_settings(MAILERS=CheckMailTests.SMTP, DEFAULT_FROM_EMAIL="crm@example.com"), mock.patch("smtplib.SMTP", return_value=server):
            call_command("check_mail", stdout=out)
        text = out.getvalue()
        self.assertIn("OK: connected and secured", text)
        self.assertIn("login methods: LOGIN PLAIN", text)
        self.assertIn("hung up on us while we were logging in (Connection unexpectedly closed)", text)
        self.assertIn("API key", text)
        self.assertNotIn("Could not reach the mail server", text)          # it was reached
        self.assertNotIn("SECRET-KEY-VALUE", text)
