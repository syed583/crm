"""Declarations, company applications, applications made by staff, and the automatic account."""

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, CompanyPerson, KYCDocument, TradingAccount
from clients.onboarding import missing
from clients.tests import make_owner
from core.models import Setting
from core.tests.test_access import PASSWORD, staff
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

DECLARE = {"section": "declaration", "occupation": "Trader", "source_of_funds": "business", "annual_income": "25k_100k", "experience": "1_3",
           "tax_country": "India", "confirm": "on"}


def pdf(name="a.pdf"):
    return SimpleUploadedFile(name, b"%PDF-1.4 test", content_type="application/pdf")


@override_settings(CRM_MT5_FAKE="1", MEDIA_ROOT="test-media-onboarding")
class OnboardingTests(TestCase):
    def tearDown(self):
        import shutil
        shutil.rmtree("test-media-onboarding", ignore_errors=True)

    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.owner = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))

    def approve(self, client, who):
        self.client.force_login(who)
        r = self.client.post(reverse("staff_client_detail", args=[client.pk]), {"action": "review_kyc", "kyc-decision": "approve"}, follow=True)
        client.refresh_from_db()
        return r

    def test_company_application_made_by_staff(self):
        sales = staff("Sales")
        self.client.force_login(sales)
        r = self.client.post(reverse("staff_new_client"), {"entity_type": "company", "first_name": "Ann", "last_name": "Lee", "email": "ann@co.io",
                                                           "phone": "+971500000000", "country": "India"})
        client = Client.objects.get()
        self.assertRedirects(r, reverse("staff_client_application", args=[client.pk]))
        self.assertEqual((client.onboarded_by, client.entity_type), (sales, "company"))
        url = reverse("staff_client_application", args=[client.pk])
        self.assertEqual(len(missing(client)), 5)
        self.client.post(url, DECLARE)
        self.client.post(url, {"section": "company", "company_name": "Lee Ltd", "registration_number": "R1", "country_of_incorporation": "India",
                               "address": "1 Road", "business": "Trading"})
        self.client.post(url, {"section": "person", "role": "ubo", "full_name": "Ann Lee", "ownership_pct": "100", "id_document": pdf()})
        self.client.post(url, {"section": "person", "role": "signatory", "full_name": "Ann Lee"})
        self.client.post(url, {"section": "person", "role": "ubo", "full_name": "Bad", "ownership_pct": "150"})
        self.client.post(url, {"section": "document", "doc_type": "certificate_of_incorporation", "file": pdf("cert.pdf")})
        self.assertEqual((missing(client), CompanyPerson.objects.count()), ([], 2))
        self.client.post(url, {"section": "submit"})
        client.refresh_from_db()
        self.assertEqual(client.kyc_status, "pending")
        # the maker cannot approve (and Sales may not anyway); a compliance colleague can
        self.assertContains(self.approve(client, sales), "Your role cannot do this")
        self.approve(client, staff("Compliance"))
        self.assertEqual(client.kyc_status, "approved")

    def test_client_must_declare_and_account_opens_by_itself(self):
        user = get_user_model().objects.create_user("bo@x.io", password=PASSWORD, email="bo@x.io")
        client = Client.objects.create(user=user, country="India", kyc_status="pending")
        self.assertContains(self.approve(client, self.owner), "Still needed: the declarations")
        self.assertEqual(client.kyc_status, "pending")
        self.client.force_login(user)
        self.client.post(reverse("client_application"), {**DECLARE, "confirm": ""})
        self.assertEqual(len(missing(client)), 1)
        self.client.post(reverse("client_application"), DECLARE)
        Setting.set("auto_account_mapping", str(self.m.pk))
        Setting.set("auto_account_leverage", str(self.lev.pk))
        self.assertContains(self.approve(client, self.owner), "opened automatically")
        self.assertEqual(TradingAccount.objects.filter(client=client, kind="live").count(), 1)
        self.assertNotContains(self.approve(client, self.owner), "opened automatically")

    def test_company_documents_are_not_offered_to_a_person(self):
        user = get_user_model().objects.create_user("c@x.io", password=PASSWORD)
        Client.objects.create(user=user, country="India")
        self.client.force_login(user)
        page = self.client.get(reverse("client_application"))
        self.assertNotContains(page, "Certificate of incorporation")
        self.client.post(reverse("client_application"), {"section": "type", "entity_type": "company"})
        self.assertContains(self.client.get(reverse("client_application")), "Certificate of incorporation")
        self.client.post(reverse("client_application"), {"section": "document", "doc_type": "memorandum",
                                                         "file": SimpleUploadedFile("x.pdf", b"<html>", content_type="application/pdf")})
        self.assertFalse(KYCDocument.objects.exists())
