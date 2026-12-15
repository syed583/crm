"""Partner applications need proof; staff review it; disguised files are refused."""

import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, KYCDocument
from clients.tests import make_owner
from ib.models import IBProfile

PNG = b"\x89PNG\r\n\x1a\nimage"
HTML = b"<html><script>alert(1)</script></html>"


def upload(name="clients.png", body=PNG, kind="image/png"):
    return SimpleUploadedFile(name, body, content_type=kind)


@override_settings(CRM_MT5_FAKE="1", MEDIA_ROOT=tempfile.mkdtemp())
class ProofTests(TestCase):
    def setUp(self):
        u = get_user_model().objects.create_user("pat", password="p" * 12, first_name="Pat", email="p@x.io")
        self.c = Client.objects.create(user=u, country="AE")
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.client.force_login(u)

    DETAILS = {"trading_years": "5", "ib_since": "2021-03", "monthly_lots": "120"}

    def apply(self, **data):
        return self.client.post(reverse("partner_home"), {**self.DETAILS, **data}, follow=True)

    def test_the_application_needs_years_ib_since_and_turnover_and_staff_sees_them(self):
        for bad, text in (({"trading_years": ""}, "how many years"), ({"trading_years": "99"}, "how many years"), ({"ib_since": ""}, "since which month"),
                          ({"ib_since": "2999-01"}, "since which month"), ({"monthly_lots": ""}, "how many lots"), ({"monthly_lots": "-3"}, "how many lots")):
            self.assertContains(self.apply(previous_broker="Old Broker", proof=upload(), **bad), text)
        self.assertFalse(IBProfile.objects.exists())
        self.apply(previous_broker="Old Broker", proof=upload())
        ib = IBProfile.objects.get()
        self.assertEqual((ib.trading_years, str(ib.ib_since), str(ib.monthly_lots)), (5, "2021-03-01", "120.00"))
        self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_ib_detail", args=[ib.pk]))
        for text in ("5 years", "March 2021", "120.00 lots"):
            self.assertContains(r, text)

    def test_the_partners_list_shows_each_applicants_years_ib_since_and_turnover(self):
        self.apply(previous_broker="Old Broker", proof=upload())
        self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_ibs"))
        for text in ("Application", "5 yrs trading", "IB since Mar 2021", "120 lots / month"):
            self.assertContains(r, text)

    def test_the_application_needs_no_file_and_the_page_has_no_upload(self):
        page = self.client.get(reverse("partner_home"))
        self.assertNotContains(page, 'type="file"')
        self.assertNotContains(page, "Proof screenshots")
        self.assertNotContains(page, "multipart/form-data")
        self.assertContains(self.apply(proof=upload()), "which broker")                  # the broker is still needed
        self.assertFalse(IBProfile.objects.exists())
        self.assertContains(self.apply(previous_broker="Old Broker"), "Application received")
        ib = IBProfile.objects.get()
        self.assertEqual((ib.status, ib.proofs.count()), ("pending", 0))
        page = self.client.get(reverse("partner_home"))
        self.assertNotContains(page, 'type="file"')
        self.assertContains(page, "Your application is with our team")

    def test_disguised_file_is_refused_and_nothing_is_saved(self):
        r = self.apply(previous_broker="Old Broker", proof=upload("proof.html", HTML, "image/png"))
        self.assertContains(r, "Upload a JPEG, PNG or PDF")
        self.assertFalse(IBProfile.objects.exists())
        r = self.client.post(reverse("client_kyc"), {"doc_type": "passport", "consent": "on", "file": upload("id.html", HTML, "image/jpeg")}, follow=True)
        self.assertFalse(KYCDocument.objects.exists())
        # a real picture with a web page name is stored as a picture
        self.apply(previous_broker="Old Broker", proof=upload("evil.html", PNG, "text/html"))
        proof = IBProfile.objects.get().proofs.get()
        self.assertTrue(proof.file.name.endswith(".png"))
        self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_ib_proof", args=[proof.pk]))
        self.assertEqual((r["Content-Type"], r["X-Content-Type-Options"]), ("image/png", "nosniff"))

    def test_staff_review_turn_down_and_resubmit(self):
        self.apply(previous_broker="Old Broker", previous_clients="40", proof=upload())
        ib = IBProfile.objects.get()
        self.assertEqual((ib.status, ib.previous_broker, ib.previous_clients, ib.proofs.count()), ("pending", "Old Broker", 40, 1))
        # the applicant cannot open the staff file link, staff can
        proof = ib.proofs.get()
        self.assertNotEqual(self.client.get(reverse("staff_ib_proof", args=[proof.pk])).status_code, 200)
        self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_ib_detail", args=[ib.pk]))
        self.assertContains(r, "Old Broker")
        self.assertContains(r, reverse("staff_ib_proof", args=[proof.pk]))
        self.client.post(reverse("staff_ib_detail", args=[ib.pk]), {"action": "reject", "reason": "Screenshot is not readable"})
        ib.refresh_from_db()
        self.assertEqual(ib.status, "rejected")
        self.client.force_login(self.c.user)
        self.assertContains(self.client.get(reverse("partner_home")), "Screenshot is not readable")
        self.apply(action="proof", proof=upload("better.pdf", b"%PDF-1.7 proof", "application/pdf"))
        ib.refresh_from_db()
        self.assertEqual((ib.status, ib.reject_reason, ib.proofs.count()), ("pending", "", 2))
