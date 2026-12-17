"""KYC fully automatic through Sumsub: the client verifies on Sumsub's page and uploads nothing to the CRM, Sumsub's GREEN approves by itself,
a RED is final or can be retried, and nobody on staff can approve. No network: every Sumsub call goes to a fake."""

import json
import os
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients import kyc_sumsub
from clients.models import AuditLog, Client, Declaration, KYCDocument
from clients.services import AccountRuleError, review_kyc
from clients.tests import make_owner
from clients.tests import test_kyc_sumsub as base

LINK = "https://in.sumsub.com/websdk/p/abc"


class Fake(base.FakeSumsub):
    def __call__(self, method, uri, body, headers):
        if uri.endswith("/websdkLink"):
            self.calls.append((method, uri.split("?")[0]))
            return 200, json.dumps({"url": LINK}).encode()
        return super().__call__(method, uri, body, headers)


GREEN = {"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "GREEN"}}
RED_RETRY = {"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "RED", "reviewRejectType": "RETRY", "clientComment": "The photo is blurry."}}
RED_FINAL = {"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "RED", "reviewRejectType": "FINAL", "clientComment": "Forged document."}}


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), CRM_OCR_ENABLED=False)
class AutomaticKYCTests(TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, base.ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        kyc_sumsub.set_on(True)
        u = get_user_model().objects.create_user("amy@x.io", password="p" * 12, first_name="Amy", last_name="Lee", email="amy@x.io")
        self.amy = Client.objects.create(user=u, country="United Arab Emirates", phone="501234567", imported_from_mt5=True,
                                   terms_accepted_at=timezone.now())     # an imported client who never did KYC
        self.staff = make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True))
        self.client.force_login(u)

    def declare(self):
        Declaration.objects.create(client=self.amy, occupation="Engineer", source_of_funds="salary", annual_income="under_25k",
                                   experience="none", tax_country="India")

    def start(self, fake=None):
        fake = fake or Fake()
        with mock.patch("clients.sumsub._send", fake):
            r = self.client.post(reverse("client_kyc"), {"action": "verify"})
        self.amy.refresh_from_db()
        return r, fake

    def open_page(self, review=None):
        fake = Fake(review=review or {})
        with mock.patch("clients.sumsub._send", fake):
            r = self.client.get(reverse("client_kyc"))
        self.amy.refresh_from_db()
        return r, fake

    def test_the_page_has_no_upload_form_and_one_button_to_sumsub(self):
        r = self.client.get(reverse("client_kyc"))
        self.assertContains(r, "Start the verification")
        self.assertContains(r, "You do not upload documents to us")
        self.assertNotContains(r, "enctype")                                     # no upload form of any kind
        self.assertNotContains(r, "Face check")

    def test_starting_makes_the_applicant_and_sends_the_client_to_sumsubs_page_with_no_documents(self):
        r, fake = self.start()
        self.assertEqual(r.url, LINK)
        self.assertEqual((self.amy.sumsub_applicant_id, self.amy.kyc_status), ("app-77", "pending"))
        self.assertEqual(KYCDocument.objects.count(), 0)                          # the CRM stores nothing
        self.assertFalse([p for p in fake.paths() if "idDoc" in p or p.endswith("/status/pending")])    # and sends no document to Sumsub
        self.assertTrue(AuditLog.objects.filter(action="sumsub_verification_opened", client=self.amy).exists())
        # coming back: still waiting, the same applicant is reused
        page, _ = self.open_page({"reviewStatus": "pending"})
        self.assertContains(page, "We are checking your identity")
        self.assertContains(page, "Continue the verification")
        again, fake2 = self.start()
        self.assertEqual(again.url, LINK)
        self.assertNotIn("/resources/applicants", fake2.paths())                  # no second applicant

    def test_green_approves_by_itself_when_the_client_comes_back(self):
        self.declare()
        self.start()
        page, _ = self.open_page(GREEN)
        self.assertContains(page, "You are verified")
        self.assertEqual((self.amy.kyc_status, self.amy.sumsub_answer, self.amy.kyc_reviewed_by_id), ("approved", "GREEN", None))   # no reviewer: Sumsub alone
        self.assertTrue(AuditLog.objects.filter(action="kyc_approved", client=self.amy).exists())

    def test_green_with_the_declarations_still_open_approves_the_moment_they_are_in(self):
        self.start()
        page, _ = self.open_page(GREEN)
        self.assertContains(page, "Your identity is confirmed")
        self.assertEqual(self.amy.kyc_status, "pending")
        data = {"section": "declaration", "occupation": "Employed (job)", "source_of_funds": "salary", "annual_income": "under_25k",
                "experience": "none", "tax_country": "India", "confirm": "on"}
        self.client.post(reverse("client_application"), data)
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "approved")

    def test_a_retry_red_lets_the_client_verify_again_and_a_later_green_approves(self):
        self.declare()
        self.start()
        page, _ = self.open_page(RED_RETRY)
        self.assertEqual(self.amy.kyc_status, "rejected")
        self.assertContains(page, "Verify again")
        self.assertContains(page, "blurry")
        self.start()                                                              # starts again: pending
        self.assertEqual(self.amy.kyc_status, "pending")
        page, _ = self.open_page(GREEN)
        self.assertEqual((self.amy.kyc_status, self.amy.sumsub_answer), ("approved", "GREEN"))

    def test_a_final_red_cannot_be_sent_again(self):
        self.start()
        page, _ = self.open_page(RED_FINAL)
        self.assertContains(page, "could not be verified")
        self.assertNotContains(page, "Start the verification")
        r, fake = self.start()
        self.assertEqual(fake.calls, [])                                          # nothing asked of Sumsub
        self.assertEqual(self.amy.kyc_status, "rejected")
        with self.assertRaises(AccountRuleError):
            kyc_sumsub.begin(self.amy)

    def test_a_client_declined_by_compliance_cannot_start_again(self):
        self.amy.kyc_status, self.amy.kyc_reviewed_by, self.amy.kyc_reject_reason = "rejected", self.staff, "Sanctions match"
        self.amy.save()
        page = self.client.get(reverse("client_kyc"))
        self.assertContains(page, "We could not verify you")
        r, fake = self.start()
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.amy.kyc_status, "rejected")

    def test_a_client_approved_by_hand_stays_approved(self):
        self.amy.kyc_status, self.amy.kyc_reviewed_by = "approved", self.staff
        self.amy.save()
        self.assertContains(self.client.get(reverse("client_kyc")), "You are verified")
        with self.assertRaises(AccountRuleError):
            kyc_sumsub.begin(self.amy)

    def test_nobody_on_staff_can_approve_even_after_a_green(self):
        self.declare()
        self.start()
        with mock.patch("clients.sumsub._send", Fake(review=GREEN)):
            kyc_sumsub.refresh(self.amy)
        self.amy.kyc_status, self.amy.kyc_reviewed_by = "pending", None
        self.amy.save()
        with self.assertRaises(AccountRuleError):
            review_kyc(self.amy, approve=True, reviewer=self.staff)
        self.client.force_login(self.staff)
        r = self.client.post(reverse("staff_client_detail", args=[self.amy.pk]), {"action": "review_kyc", "kyc-decision": "approve"}, follow=True)
        self.assertContains(r, "Staff cannot approve a client")
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "pending")

    def test_staff_can_still_reject_and_the_page_says_sumsub_decides(self):
        self.start()
        self.client.force_login(self.staff)
        page = self.client.get(reverse("staff_client_detail", args=[self.amy.pk]))
        self.assertContains(page, "Decided automatically by Sumsub")
        self.assertContains(page, "Reject this client")
        self.assertNotContains(page, "Record decision")
        self.assertNotContains(page, "Send documents again")
        self.client.post(reverse("staff_client_detail", args=[self.amy.pk]), {"action": "review_kyc", "kyc-decision": "reject", "kyc-reason": "Fake ID"})
        self.amy.refresh_from_db()
        self.assertEqual((self.amy.kyc_status, self.amy.kyc_reviewed_by_id), ("rejected", self.staff.pk))

    def test_old_documents_are_shown_for_the_record_without_review_buttons(self):
        KYCDocument.objects.create(client=self.amy, doc_type="passport", file="x.jpg", original_name="x.jpg")
        self.client.force_login(self.staff)
        page = self.client.get(reverse("staff_client_detail", args=[self.amy.pk]))
        self.assertContains(page, "kept for the record; Sumsub decides")
        self.assertNotContains(page, 'value="review_document"')

    def test_the_scheduled_job_asks_sumsub_and_approves_on_green(self):
        self.declare()
        self.start()
        with mock.patch("clients.sumsub._send", Fake(review=GREEN)):
            text = kyc_sumsub.refresh_waiting()
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "approved")
        self.assertIn("1 asked: approved 1", text)
        with mock.patch("clients.sumsub._send", Fake()) as send:
            self.assertEqual(kyc_sumsub.refresh_waiting(), "0 asked: nobody waiting")      # nobody left; Sumsub not called
        kyc_sumsub.set_on(False)
        self.assertEqual(kyc_sumsub.refresh_waiting(), "Sumsub is off")

    def test_with_sumsub_off_the_manual_flow_is_still_there(self):
        kyc_sumsub.set_on(False)
        page = self.client.get(reverse("client_kyc"))
        self.assertNotContains(page, "Start the verification")
        self.assertContains(page, "enctype")                                      # the upload form
