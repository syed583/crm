"""Document text scan: reading dates and coded lines, comparing with the client's details, and the upload flow."""

import datetime
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import ocr
from clients.models import Client, KYCDocument
from clients.tests import make_owner

LINES = ["REPUBLIC OF SAMPLELAND PASSPORT", "Surname: CLIENT", "Given names: SAMPLE", "Passport No: X1234567",
         "Date of birth: 15 MAR 1990", "Date of expiry: 20 NOV 2031"]
# check digits below are computed for these made-up values
MRZ = ["P<SMPCLIENT<<SAMPLE<<<<<<<<<<<<<<<<<<<<<<<<<<", "X12345674" + "0SMP"[1:] + "900315" + str(ocr.check_digit("900315")) + "M"
       + "311120" + str(ocr.check_digit("311120")) + "<<<<<<<<<<<<<<00"]


class ReadingTests(TestCase):
    def test_matches_client_details(self):
        r = ocr.analyse(LINES, first_name="Sample", last_name="Client", date_of_birth=datetime.date(1990, 3, 15))
        self.assertEqual((r["readable"], r["name_match"], r["dob_match"], r["expiry"], r["expired"], r["document_number"]),
                         (True, "yes", True, "2031-11-20", False, "X1234567"))
        other = ocr.analyse(LINES, first_name="Maria", last_name="Gomez", date_of_birth=datetime.date(1985, 1, 1))
        self.assertEqual((other["name_match"], other["dob_match"]), ("no", False))

    def test_expired_and_unreadable(self):
        old = ocr.analyse(["Valid until 01/02/2020", "Name: Sample Client and more text"], first_name="Sample", last_name="Client", date_of_birth=None)
        self.assertEqual((old["expired"], old["expiry"], old["dob_match"]), (True, "2020-02-01", None))
        self.assertFalse(ocr.analyse(["x", ".."], first_name="Sample", last_name="Client", date_of_birth=None)["readable"])

    def test_coded_lines(self):
        number = "X1234567<"
        line2 = number + str(ocr.check_digit(number)) + "SMP" + "900315" + str(ocr.check_digit("900315")) + "M" + "311120" + str(ocr.check_digit("311120"))
        got = ocr.parse_mrz(["P<SMPCLIENT<<SAMPLE", line2])
        self.assertEqual((got["document_number"], got["nationality"], got["birth"], got["expiry"], got["checks_ok"]),
                         ("X1234567", "SMP", datetime.date(1990, 3, 15), datetime.date(2031, 11, 20), True))
        broken = line2[:19] + str((int(line2[19]) + 1) % 10) + line2[20:]
        self.assertFalse(ocr.parse_mrz(["P<SMPCLIENT<<SAMPLE", broken])["checks_ok"])


@override_settings(CRM_OCR_ENABLED=True, MEDIA_ROOT=tempfile.mkdtemp())
class UploadScanTests(TestCase):
    def setUp(self):
        u = get_user_model().objects.create_user("sample", password="p" * 12, first_name="Sample", last_name="Client", email="s@x.io")
        self.c = Client.objects.create(user=u, country="AE", date_of_birth=datetime.date(1990, 3, 15))
        self.client.force_login(u)

    def upload(self, doc_type="passport"):
        return self.client.post(reverse("client_kyc"), {"doc_type": doc_type, "consent": "on",
                                "file": SimpleUploadedFile("camera-photo.jpg", b"\xff\xd8\xffphoto", content_type="image/jpeg")}, follow=True)

    def test_upload_is_scanned_and_staff_see_the_result(self):
        with mock.patch.object(ocr, "read_lines", return_value=LINES):
            r = self.upload()
        doc = KYCDocument.objects.get()
        self.assertEqual((doc.scan["name_match"], doc.scan["dob_match"], doc.expires_on), ("yes", True, datetime.date(2031, 11, 20)))
        self.assertContains(r, "text read")
        self.assertEqual(list(doc.ocr_data), ["sealed"])                                   # stored encrypted, not readable in the database
        self.assertNotIn("1990", str(doc.ocr_data) + doc.ocr_text)
        self.assertContains(r, "Take a photo")
        self.assertEqual(self.c.__class__.objects.get(pk=self.c.pk).kyc_status, "not_started")     # a scan never approves anyone
        staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.client.force_login(staff)
        r = self.client.get(reverse("staff_client_detail", args=[self.c.pk]))
        self.assertContains(r, "name matches")
        self.assertContains(r, "birth date matches")
        with mock.patch.object(ocr, "read_lines", return_value=["Valid until 01/02/2020 Someone Else entirely"]):
            r = self.client.post(reverse("staff_client_detail", args=[self.c.pk]), {"action": "scan_document", "doc_id": doc.pk}, follow=True)
        self.assertContains(r, "name not found")
        # a sales person sees the client's page but not what was read from the passport
        from django.contrib.auth.models import Group
        sales = get_user_model().objects.create_user("seller", password="s" * 12, is_staff=True)
        sales.groups.add(Group.objects.get(name="Sales"))
        self.client.force_login(sales)
        r = self.client.get(reverse("staff_client_detail", args=[self.c.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "shown only to staff who may open documents")
        self.assertNotContains(r, "Text read from the document")
        self.assertNotContains(r, "Someone Else")

    def test_failed_scan_keeps_the_upload_and_selfies_are_skipped(self):
        with mock.patch.object(ocr, "read_lines", side_effect=ocr.OCRUnavailable("scanner off")):
            self.upload()
        self.assertEqual(KYCDocument.objects.get().scan, {"error": "scanner off"})
        with mock.patch.object(ocr, "read_lines") as reader:
            self.upload("selfie")
        reader.assert_not_called()

    def test_unreadable_photo_asks_for_a_retake(self):
        with mock.patch.object(ocr, "read_lines", return_value=[]):
            r = self.upload()
        self.assertContains(r, "sharper photo")
