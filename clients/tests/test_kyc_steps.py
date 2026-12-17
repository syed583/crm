"""An ID card needs both sides, a rejected document does not count, and the team is only asked once everything is in."""

import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import kyc
from clients.models import Client, KYCDocument


def jpg(name="p.jpg"):
    return SimpleUploadedFile(name, b"\xff\xd8\xffphoto", content_type="image/jpeg")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), CRM_OCR_ENABLED=False)
class KYCStepTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("amy", password="p" * 12, first_name="Amy", email="a@x.io")
        self.amy = Client.objects.create(user=user, country="AE")
        self.client.force_login(user)

    def post(self, **data):
        return self.client.post(reverse("client_kyc"), {"consent": "on", **data}, follow=True)

    def test_id_card_front_and_back_and_the_declarations_finish_it(self):
        self.post(doc_type="national_id", file=jpg("front.jpg"))
        self.assertFalse(kyc.done(self.amy)["identity"])                      # the back is still wanted
        self.post(doc_type="national_id", file=jpg("front.jpg"), back_file=jpg("back.jpg"))
        self.assertTrue(kyc.done(self.amy)["identity"])
        self.assertTrue(KYCDocument.objects.filter(doc_type="id_back").exists())
        self.post(doc_type="proof_of_address", file=jpg())
        self.post(doc_type="bank_statement", file=jpg())
        self.post(section="face", **{f"face_{p}": jpg(f"{p}.jpg") for p in ("front", "left", "right", "up", "down")})
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "not_started")                  # the declarations are missing
        r = self.client.post(reverse("client_application"), {"section": "declaration", "occupation": "Employed (job)", "source_of_funds": "salary",
                             "annual_income": "under_25k", "experience": "none", "tax_country": "India", "confirm": "on"}, follow=True)
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "pending")
        self.assertContains(r, "We are reviewing your documents")
        KYCDocument.objects.filter(doc_type="bank_statement").update(status="rejected")
        self.assertEqual(kyc.missing(self.amy), ["a bank statement"])

    def test_passport_needs_no_back_and_a_pdf_is_not_a_face(self):
        self.post(doc_type="passport", file=jpg())
        self.assertTrue(kyc.done(self.amy)["identity"])
        pdf = {f"face_{p}": SimpleUploadedFile(f"{p}.pdf", b"%PDF-1.4 x", content_type="application/pdf") for p in ("front", "left", "right", "up", "down")}
        self.assertContains(self.post(section="face", **pdf), "photos from the camera")
        self.assertFalse(kyc.done(self.amy)["face"])
