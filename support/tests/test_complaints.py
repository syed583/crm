"""Complaints, escalation, overdue answers, and who can see which document."""

import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import AuditLog, Client, ClientFile
from clients.tests import make_owner
from core.tests.test_access import PASSWORD, staff
from support.models import Ticket


class ComplaintAndDocumentTests(TestCase):
    def setUp(self):
        media = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)     # outside the project, removed afterwards
        self.addCleanup(media.cleanup)
        swap = override_settings(MEDIA_ROOT=media.name)
        swap.enable()
        self.addCleanup(swap.disable)
        self.owner = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))
        self.amy = self.person("amy@x.io")
        self.bob = self.person("bob@x.io")

    def person(self, email):
        return Client.objects.create(user=get_user_model().objects.create_user(email, password=PASSWORD, email=email), country="India")

    def test_complaint_is_escalated_and_closed_with_an_answer(self):
        self.client.force_login(self.amy.user)
        self.client.post(reverse("client_tickets"), {"category": "complaint", "subject": "=Bad fill", "body": "please check"})
        t = Ticket.objects.get()
        self.assertEqual((t.category, t.priority), ("complaint", "high"))
        Ticket.objects.update(last_client_message_at=timezone.now() - timezone.timedelta(hours=9))
        support = staff("Support")
        self.client.force_login(support)
        self.assertContains(self.client.get(reverse("staff_tickets") + "?status=overdue"), "Bad fill")
        url = reverse("staff_ticket", args=[t.pk])
        self.client.post(url, {"action": "escalate", "to": self.owner.pk, "reason": "client lost money"})
        t.refresh_from_db()
        self.assertEqual((t.escalated_to, t.priority), (self.owner, "urgent"))
        self.assertTrue(AuditLog.objects.filter(action="ticket_escalated").exists())
        self.client.post(url, {"action": "close"})
        t.refresh_from_db()
        self.assertEqual(t.status, "open")                                   # no answer written
        self.client.post(url, {"action": "close", "resolution": "Refunded the difference"})
        t.refresh_from_db()
        self.assertEqual(t.status, "closed")
        csv = self.client.get(reverse("complaint_register") + "?csv=1").content.decode()
        self.assertIn("Refunded the difference", csv)
        self.assertIn("'=Bad fill", csv)

    def test_documents(self):
        self.client.force_login(self.owner)
        pdf = lambda: SimpleUploadedFile("a.pdf", b"%PDF-1.4 x", content_type="application/pdf")
        url = reverse("staff_client_files", args=[self.amy.pk])
        self.client.post(url, {"title": "Agreement", "kind": "agreement", "file": pdf(), "visible": "on"})
        self.client.post(url, {"title": "Internal note", "file": pdf()})
        self.client.post(reverse("company_files"), {"title": "Risk policy", "file": pdf()})
        agreement, note = ClientFile.objects.get(title="Agreement"), ClientFile.objects.get(title="Internal note")
        self.client.force_login(self.amy.user)
        page = self.client.get(reverse("client_documents"))
        self.assertContains(page, "Agreement")
        self.assertContains(page, "Risk policy")
        self.assertNotContains(page, "Internal note")
        self.assertEqual(self.client.get(reverse("file_download", args=[agreement.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("file_download", args=[note.pk])).status_code, 404)
        self.client.force_login(self.bob.user)
        self.assertEqual(self.client.get(reverse("file_download", args=[agreement.pk])).status_code, 404)
        self.client.force_login(staff("Sales"))
        self.assertEqual(self.client.get(reverse("file_download", args=[agreement.pk])).status_code, 403)
