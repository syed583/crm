"""Sumsub as the main KYC check: documents go on submit, the answer moves the status, and nobody approves without GREEN.
No network: every Sumsub call goes to a fake that records it."""

import hashlib
import hmac
import json
import os
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import kyc_sumsub, sumsub
from clients.models import AuditLog, Client, Declaration, KYCDocument
from clients.services import AccountRuleError, review_kyc, submit_kyc
from clients.tests import make_owner

ENV = {"SUMSUB_APP_TOKEN": "prd:tok.en", "SUMSUB_SECRET_KEY": "sec-456", "SUMSUB_LEVEL_NAME": "CRM_LEVEL", "SUMSUB_WEBHOOK_SECRET": "hook-secret"}
PHOTO = b"\xff\xd8\xffsecret-photo-bytes"


class FakeSumsub:
    """Answers like Sumsub and remembers what was asked, never the bytes it saw beyond one check."""

    def __init__(self, review=None, fail_on=None):
        self.calls, self.review, self.fail_on, self.saw_photo = [], review or {}, fail_on, False

    def __call__(self, method, uri, body, headers):
        self.calls.append((method, uri.split("?")[0]))
        self.saw_photo = self.saw_photo or PHOTO in body
        assert headers["X-App-Access-Sig"] == sumsub.sign("sec-456", headers["X-App-Access-Ts"], method, uri, body)
        if self.fail_on and self.fail_on in uri:
            return 400, b'{"description": "Invalid document"}'
        if uri.startswith("/resources/applicants?"):
            return 201, b'{"id": "app-77"}'
        if uri.endswith("/one"):
            return 200, json.dumps({"id": "app-77", "review": self.review}).encode()
        return 200, b"{}"

    def paths(self):
        return [p for _, p in self.calls]


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), CRM_OCR_ENABLED=False)
class SumsubKYCTests(TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        kyc_sumsub.set_on(True)
        u = get_user_model().objects.create_user("amy@x.io", password="p" * 12, first_name="Amy", last_name="Lee", email="amy@x.io")
        self.amy = Client.objects.create(user=u, country="United Arab Emirates", phone="501234567")
        for doc_type in ("national_id", "id_back", "proof_of_address", "bank_statement", "selfie", "face_left"):
            KYCDocument.objects.create(client=self.amy, doc_type=doc_type, file=SimpleUploadedFile(f"{doc_type}.jpg", PHOTO, content_type="image/jpeg"))
        Declaration.objects.create(client=self.amy, occupation="Engineer", source_of_funds="salary", annual_income="under_25k",
                                   experience="none", tax_country="India")
        self.staff = make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True))

    def submit(self, fake):
        with mock.patch("clients.sumsub._send", fake):
            submit_kyc(self.amy)
        self.amy.refresh_from_db()

    def test_submitting_sends_the_documents_and_asks_for_the_review(self):
        fake = FakeSumsub()
        self.submit(fake)
        self.assertEqual(self.amy.sumsub_applicant_id, "app-77")
        self.assertEqual((self.amy.kyc_status, self.amy.sumsub_review_status), ("pending", "pending"))
        uploads = [p for p in fake.paths() if p.endswith("/info/idDoc")]
        self.assertEqual(len(uploads), 4)                                    # ID front, back, proof of address, selfie; not the bank or extra face shots
        self.assertEqual(fake.paths()[0], "/resources/applicants")
        self.assertEqual(fake.paths()[-1], "/resources/applicants/app-77/status/pending")
        self.assertTrue(fake.saw_photo)
        log = " ".join(AuditLog.objects.values_list("detail", flat=True))
        self.assertNotIn("secret-photo-bytes", log)
        self.assertNotIn("sec-456", log)
        self.assertNotIn("prd:tok.en", log)

    def test_the_applicant_gets_the_clients_details_and_the_country_in_three_letters(self):
        bodies = []

        def send(method, uri, body, headers):
            bodies.append(body)
            return FakeSumsub()(method, uri, body, headers)
        self.submit(send)
        first = json.loads(bodies[0])
        self.assertEqual(first["externalUserId"], f"stg-client-{self.amy.pk}")
        self.assertEqual(first["fixedInfo"], {"firstName": "Amy", "lastName": "Lee", "country": "ARE"})
        uploads = b" ".join(bodies[1:-1])
        for meta in (b'{"idDocType": "ID_CARD", "country": "ARE", "idDocSubType": "FRONT_SIDE"}', b'"idDocSubType": "BACK_SIDE"',
                     b'"idDocType": "UTILITY_BILL"', b'"idDocType": "SELFIE"'):
            self.assertIn(meta, uploads)
        self.assertEqual(kyc_sumsub.iso3("AE"), "ARE")
        self.assertEqual(kyc_sumsub.iso3("Nowhere"), "")

    def test_missing_face_check_means_waiting_for_the_client_not_a_failure(self):
        def send(method, uri, body, headers):
            if uri.endswith("/status/pending"):
                return 409, b'{"description": "Not all required documents or data are submitted. Make sure to complete [SELFIE, PROOF_OF_RESIDENCE] verification steps "}'
            return FakeSumsub()(method, uri, body, headers)
        self.submit(send)
        self.assertEqual((self.amy.kyc_status, self.amy.sumsub_review_status), ("pending", "init"))
        self.assertIn("Waiting for the client to finish", self.amy.sumsub_note)
        self.assertIn("selfie, proof of residence", self.amy.sumsub_note)
        self.assertFalse(AuditLog.objects.filter(action="sumsub_error").exists())
        self.client.force_login(self.amy.user)
        self.assertContains(self.client.get(reverse("client_kyc")), "Continue the verification")

    def test_a_failure_is_written_down_and_does_not_block_the_submission(self):
        self.submit(FakeSumsub(fail_on="/info/idDoc"))
        self.assertEqual(self.amy.kyc_status, "pending")
        self.assertIn("Invalid document", self.amy.sumsub_note)
        self.assertTrue(AuditLog.objects.filter(action="sumsub_error").exists())

    def test_nobody_approves_without_green_and_green_approves(self):
        self.submit(FakeSumsub())
        with self.assertRaises(AccountRuleError):
            review_kyc(self.amy, approve=True, reviewer=self.staff)
        self.client.force_login(self.staff)
        r = self.client.post(reverse("staff_client_detail", args=[self.amy.pk]), {"action": "review_kyc", "kyc-decision": "approve"}, follow=True)
        self.assertContains(r, "KYC is decided by Sumsub automatically")
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "pending")
        green = FakeSumsub(review={"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "GREEN"}})
        with mock.patch("clients.sumsub._send", green):
            self.client.get(reverse("staff_client_detail", args=[self.amy.pk]))     # opening the page asks Sumsub
        self.amy.refresh_from_db()
        self.assertEqual((self.amy.sumsub_answer, self.amy.kyc_status), ("GREEN", "approved"))
        self.assertEqual(green.calls, [("GET", "/resources/applicants/app-77/one")])

    def test_red_rejects_with_sumsubs_reason_and_waiting_changes_nothing(self):
        self.submit(FakeSumsub())
        waiting = FakeSumsub(review={"reviewStatus": "pending"})
        with mock.patch("clients.sumsub._send", waiting):
            self.assertEqual(kyc_sumsub.refresh(self.amy), "pending")
        self.assertEqual(self.amy.kyc_status, "pending")
        red = FakeSumsub(review={"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "RED", "reviewRejectType": "RETRY",
                                                                               "clientComment": "The photo of the ID is blurry."}})
        with mock.patch("clients.sumsub._send", red):
            self.assertEqual(kyc_sumsub.refresh(self.amy), "rejected")
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "rejected")
        self.assertIn("blurry", self.amy.kyc_reject_reason)
        self.assertTrue(self.amy.kyc_reject_reason.startswith("Please fix and send again"))

    def test_green_waits_for_the_crms_own_checks(self):
        Declaration.objects.filter(client=self.amy).delete()
        self.amy.kyc_status = "pending"
        self.amy.sumsub_applicant_id = "app-77"
        self.amy.save()
        self.assertEqual(kyc_sumsub.apply_review(self.amy, "completed", {"reviewAnswer": "GREEN"}), "green, CRM checks still open")
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "pending")

    def webhook(self, payload, secret="hook-secret", alg="HMAC_SHA256_HEX"):
        body = json.dumps(payload).encode()
        digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return self.client.post(reverse("sumsub_webhook"), body, content_type="application/json",
                                HTTP_X_PAYLOAD_DIGEST=digest, HTTP_X_PAYLOAD_DIGEST_ALG=alg)

    def test_the_webhook_needs_a_good_signature_and_then_updates_the_status(self):
        self.submit(FakeSumsub())
        msg = {"type": "applicantReviewed", "applicantId": "app-77", "reviewStatus": "completed", "reviewResult": {"reviewAnswer": "GREEN"}}
        self.assertEqual(self.webhook(msg, secret="wrong").status_code, 403)
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "pending")
        r = self.webhook(msg)
        self.assertEqual((r.status_code, r.json()["result"]), (200, "approved"))
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "approved")
        self.assertEqual(self.webhook({"applicantId": "nobody"}).json()["result"], "unknown applicant")
        with mock.patch.dict(os.environ, {"SUMSUB_WEBHOOK_SECRET": ""}):
            self.assertEqual(self.webhook(msg).status_code, 404)              # without the secret the address does not exist

    def test_off_means_the_old_flow_and_the_owner_switches_it(self):
        kyc_sumsub.set_on(False)
        fake = FakeSumsub()
        self.submit(fake)
        self.assertEqual((fake.calls, self.amy.sumsub_applicant_id), ([], ""))
        review_kyc(self.amy, approve=True, reviewer=self.staff)              # the team decides as before
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("sumsub_settings")), "OFF")
        levels = lambda method, uri, body, headers: (200, b'{"items": [{"name": "CRM_LEVEL"}]}')
        with mock.patch("clients.sumsub._send", levels), mock.patch.dict(os.environ, {"SUMSUB_LEVEL_NAME": "syed"}):
            r = self.client.post(reverse("sumsub_settings"), {"action": "on"}, follow=True)
        self.assertContains(r, "is not one of your Sumsub levels")             # a token name or a typo never switches it on
        self.assertFalse(kyc_sumsub.is_on())
        with mock.patch("clients.sumsub._send", levels):
            self.client.post(reverse("sumsub_settings"), {"action": "on"})
        self.assertTrue(kyc_sumsub.is_on())
        with mock.patch.dict(os.environ, {"SUMSUB_LEVEL_NAME": ""}):
            kyc_sumsub.set_on(False)
            r = self.client.post(reverse("sumsub_settings"), {"action": "on"}, follow=True)
            self.assertContains(r, "SUMSUB_LEVEL_NAME is empty")
            self.assertFalse(kyc_sumsub.is_on())

    def test_the_client_starts_sumsubs_face_check_from_the_waiting_page(self):
        self.submit(FakeSumsub())
        self.client.force_login(self.amy.user)
        self.assertContains(self.client.get(reverse("client_kyc")), "Continue the verification")

        def link(method, uri, body, headers):
            self.assertEqual(uri, "/resources/sdkIntegrations/levels/-/websdkLink")
            self.assertEqual(json.loads(body)["userId"], f"stg-client-{self.amy.pk}")
            return 200, b'{"url": "https://in.sumsub.com/websdk/p/abc"}'
        with mock.patch("clients.sumsub._send", link):
            r = self.client.post(reverse("client_sumsub_face_check"))
        self.assertEqual(r.url, "https://in.sumsub.com/websdk/p/abc")
