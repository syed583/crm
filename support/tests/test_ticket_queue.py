"""Ticket ID, priority from the topic, the queue in the order tickets were raised, and who may reply."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.tests import make_owner
from core.models import StaffAccess, ensure_roles
from support.models import Ticket

User = get_user_model()


@override_settings(CRM_REQUIRE_2FA=False)
class TicketQueueTests(TestCase):
    def setUp(self):
        self.staff = make_owner(User.objects.create_user("boss", password="s" * 12, is_staff=True))
        u = User.objects.create_user("alice", password="p" * 12, first_name="Alice", email="a@x.io")
        self.c = Client.objects.create(user=u, country="AE")

    def raise_ticket(self, category, subject="help"):
        self.client.force_login(self.c.user)
        return self.client.post(reverse("client_tickets"), {"subject": subject, "body": "please", "channel": "chat", "category": category}, follow=True)

    def test_priority_comes_from_the_topic(self):
        for category in ("payment", "account", "kyc", "question", "technical", "complaint"):
            self.raise_ticket(category, subject=category)
        got = {t.category: t.get_priority_display() for t in Ticket.objects.all()}
        self.assertEqual(got, {"payment": "High", "account": "Medium", "kyc": "Low", "question": "Low", "technical": "Low", "complaint": "High"})

    def test_the_client_gets_the_ticket_id(self):
        r = self.raise_ticket("payment", subject="Deposit missing")
        t = Ticket.objects.get()
        self.assertEqual(t.ref, f"TKT-{t.pk:06d}")
        self.assertContains(r, f"Your ticket {t.ref} is open")
        self.assertContains(self.client.get(reverse("client_tickets")), t.ref)

    def test_the_queue_shows_the_first_raised_at_the_top(self):
        first = Ticket.objects.create(client=self.c, subject="first", category="question")
        second = Ticket.objects.create(client=self.c, subject="second", category="payment")
        Ticket.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(hours=2))
        Ticket.objects.filter(pk=second.pk).update(created_at=timezone.now() - timedelta(hours=1))
        first.refresh_from_db(); first.subject = "first, answered later"; first.save()     # a newer activity must not move it down
        self.client.force_login(self.staff)
        for status in ("", "needs_reply"):
            r = self.client.get(reverse("staff_tickets"), {"status": status})
            self.assertEqual([t.pk for t in r.context["tickets"]], [first.pk, second.pk])
        r = self.client.get(reverse("staff_tickets"))
        self.assertContains(r, first.ref)
        self.assertContains(r, "Open and reply")

    def test_changing_the_topic_resets_the_priority_unless_escalated(self):
        t = Ticket.objects.create(client=self.c, subject="x", category="account", priority=Ticket.priority_for("account"))
        self.client.force_login(self.staff)
        self.client.post(reverse("staff_ticket", args=[t.pk]), {"action": "category", "category": "payment"})
        t.refresh_from_db()
        self.assertEqual(t.priority, "high")
        Ticket.objects.filter(pk=t.pk).update(escalated_at=timezone.now(), priority="urgent")
        self.client.post(reverse("staff_ticket", args=[t.pk]), {"action": "category", "category": "kyc"})
        t.refresh_from_db()
        self.assertEqual((t.category, t.priority), ("kyc", "urgent"))

    def test_staff_can_reply_and_look_only_staff_are_told_why_not(self):
        t = Ticket.objects.create(client=self.c, subject="Cannot log in", category="account", channel="chat")
        self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_ticket", args=[t.pk]))
        self.assertContains(r, 'id="reply"')
        self.assertContains(r, f"Reply to {self.c}")
        ensure_roles()
        helper = User.objects.create_user("sam", password="s" * 12, is_staff=True)
        helper.groups.add(Group.objects.get(name="Support"))
        StaffAccess.objects.create(user=helper, limits={"support": "view"})
        self.client.force_login(helper)
        r = self.client.get(reverse("staff_ticket", args=[t.pk]))
        self.assertNotContains(r, 'id="reply"')
        self.assertContains(r, "your access to Support is")
