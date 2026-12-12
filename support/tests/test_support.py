from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from clients.models import Client
from clients.tests import make_owner
from support.models import Ticket

User = get_user_model()


class SupportTests(TestCase):
    def setUp(self):
        self.staff = make_owner(User.objects.create_user("staff", password="s" * 12, is_staff=True))
        u = User.objects.create_user("alice", password="p" * 12, first_name="Alice", email="a@x.io")
        self.c = Client.objects.create(user=u, country="AE")

    def test_chat_round_trip(self):
        self.client.login(username="alice", password="p" * 12)
        r = self.client.post(reverse("client_tickets"), {"subject": "Cannot log in", "body": "Help please", "channel": "chat"}, follow=True)
        t = Ticket.objects.get()
        self.assertContains(r, "Cannot log in")
        self.assertTrue(t.needs_reply)
        # staff sees it, replies with an internal note and a visible answer
        self.client.logout(); self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_tickets"), {"status": "needs_reply"})
        self.assertContains(r, "needs reply")
        self.client.post(reverse("staff_ticket", args=[t.pk]), {"action": "reply", "body": "checking", "internal": "on"})
        self.client.post(reverse("staff_ticket", args=[t.pk]), {"action": "reply", "body": "Enable connection is off on your group."})
        t.refresh_from_db()
        self.assertEqual(t.status, Ticket.Status.PENDING)
        self.assertFalse(t.needs_reply)
        # client polls and sees only the public reply
        self.client.logout(); self.client.login(username="alice", password="p" * 12)
        data = self.client.get(reverse("client_ticket_messages", args=[t.pk])).json()
        bodies = [m["body"] for m in data["messages"]]
        self.assertIn("Enable connection is off on your group.", bodies)
        self.assertNotIn("checking", bodies)
        r = self.client.get(reverse("client_ticket", args=[t.pk]))
        self.assertNotContains(r, "checking")
        # another client cannot read it
        other = User.objects.create_user("bob", password="p" * 12)
        Client.objects.create(user=other, country="AE")
        self.client.logout(); self.client.login(username="bob", password="p" * 12)
        self.assertEqual(self.client.get(reverse("client_ticket", args=[t.pk])).status_code, 404)
        # staff closes
        self.client.logout(); self.client.force_login(self.staff)
        self.client.post(reverse("staff_ticket", args=[t.pk]), {"action": "close"})
        t.refresh_from_db()
        self.assertEqual(t.status, Ticket.Status.CLOSED)


class SupportContactTests(TestCase):
    def test_the_support_page_shows_the_email_and_phone_set_in_settings(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        from clients.models import Client
        from core.models import Setting
        Setting.set("support_email", "help@example.com")
        Setting.set("support_phone", "+44 7000 000000")
        u = get_user_model().objects.create_user("sup", password="p" * 12, first_name="S", email="s@x.io")
        Client.objects.create(user=u, country="AE")
        self.client.force_login(u)
        r = self.client.get(reverse("client_tickets"))
        self.assertContains(r, "mailto:help@example.com")
        self.assertContains(r, 'href="tel:+447000000000"')
        self.assertContains(r, "+44 7000 000000")


class TicketReplyMailTests(TestCase):
    """A staff reply is marked 'emailed' only when the mail server took it; a failure is logged with its reason, never silent."""

    def setUp(self):
        from django.core import mail as django_mail  # noqa: F401
        self.staff = make_owner(User.objects.create_user("staff", password="s" * 12, is_staff=True))
        u = User.objects.create_user("alice", password="p" * 12, first_name="Alice", email="a@x.io")
        self.c = Client.objects.create(user=u, country="AE")
        self.t = Ticket.objects.create(client=self.c, subject="Login", category="account", channel="chat")
        self.client.force_login(self.staff)

    def reply(self):
        self.client.post(reverse("staff_ticket", args=[self.t.pk]), {"action": "reply", "body": "Please try again."})
        return self.t.messages.order_by("-pk").first()

    def test_mail_taken_by_the_server_is_marked_emailed(self):
        from django.test import override_settings
        with override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}):
            msg = self.reply()
        self.assertTrue(msg.emailed)

    def test_dropped_mail_is_not_marked_emailed(self):
        from django.test import override_settings
        with override_settings(MAILERS={"default": {"BACKEND": "core.mailer.NotConfiguredBackend"}}), self.assertLogs("crm.mail", level="WARNING"):
            msg = self.reply()
        self.assertFalse(msg.emailed)                                 # nothing left the server: the ticket must not say it did
        self.assertContains(self.client.get(reverse("staff_ticket", args=[self.t.pk])), "Please try again.")   # the reply is still on the ticket

    def test_a_failing_mail_server_is_logged_with_its_reason(self):
        import smtplib
        from unittest import mock
        from django.test import override_settings
        with override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}), \
                mock.patch("support.views.send_mail", side_effect=smtplib.SMTPAuthenticationError(535, b"bad key")), \
                self.assertLogs("crm.mail", level="WARNING") as logs:
            msg = self.reply()
        self.assertFalse(msg.emailed)
        self.assertIn("SMTPAuthenticationError", " ".join(logs.output))
        self.assertIn(self.t.ref, " ".join(logs.output))
