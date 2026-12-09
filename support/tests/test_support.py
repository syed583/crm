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
