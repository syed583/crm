"""When a client's KYC is approved, the documents still pending become accepted, so the client does not see them as Pending."""

from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import AuditLog, Client, KYCDocument
from clients.services import APPROVAL_NOTE, review_kyc
from clients.tests import make_owner

PHOTO = b"\xff\xd8\xffphoto-bytes"


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class DocumentsOnApprovalTests(TestCase):
    def setUp(self):
        self.staff = make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("yan", password="p" * 12, email="y@x.io", first_name="Yan")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="pending")

    def doc(self, doc_type, status="pending", note=""):
        return KYCDocument.objects.create(client=self.c, doc_type=doc_type, status=status, review_note=note,
                                          file=SimpleUploadedFile(f"{doc_type}.jpg", PHOTO, content_type="image/jpeg"))

    def test_approval_accepts_pending_documents_but_not_rejected_ones(self):
        ids, bank = self.doc("national_id"), self.doc("bank_statement", note="checked the name")
        bad = self.doc("proof_of_address", status="rejected", note="too old")
        review_kyc(self.c, approve=True, reviewer=self.staff)
        for d in (ids, bank, bad):
            d.refresh_from_db()
        self.assertEqual((ids.status, bank.status, bad.status), ("accepted", "accepted", "rejected"))
        self.assertEqual((ids.review_note, bank.review_note), (APPROVAL_NOTE, "checked the name"))     # a staff note is kept
        self.assertTrue(AuditLog.objects.filter(action="kyc_documents_accepted", client=self.c).exists())

    def test_the_client_sees_accepted_after_approval_from_the_staff_page(self):
        for t in ("national_id", "id_back", "selfie"):
            self.doc(t)
        self.client.force_login(self.staff)
        with mock.patch("clients.onboarding.missing", return_value=[]):        # the application itself is complete
            self.client.post(reverse("staff_client_detail", args=[self.c.pk]), {"action": "review_kyc", "kyc-decision": "approve"})
        self.c.refresh_from_db()
        self.assertEqual(self.c.kyc_status, "approved")
        self.assertEqual(set(self.c.documents.values_list("status", flat=True)), {"accepted"})

    def test_rejecting_kyc_leaves_documents_as_they_are(self):
        d = self.doc("national_id")
        review_kyc(self.c, approve=False, reviewer=self.staff, reason="blurry")
        d.refresh_from_db()
        self.assertEqual(d.status, "pending")

    def test_command_fixes_clients_approved_earlier_and_leaves_later_uploads(self):
        old = self.doc("national_id")
        Client.objects.filter(pk=self.c.pk).update(kyc_status="approved", kyc_reviewed_at=timezone.now())   # approved before this fix
        new = self.doc("proof_of_address")                       # uploaded after the approval: still needs a review
        out = StringIO()
        call_command("accept_approved_documents", stdout=out)
        self.assertIn("Approved clients with documents still pending: 1; documents: 1.", out.getvalue())
        self.assertIn("PREVIEW", out.getvalue())
        old.refresh_from_db()
        self.assertEqual(old.status, "pending")                  # preview changed nothing
        out = StringIO()
        call_command("accept_approved_documents", "--apply", stdout=out)
        self.assertIn("Accepted 1 document(s) of 1 client(s)", out.getvalue())
        old.refresh_from_db(); new.refresh_from_db()
        self.assertEqual((old.status, new.status), ("accepted", "pending"))
        self.assertNotIn("Yan", out.getvalue())                  # counts only, no names
