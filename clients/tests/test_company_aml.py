"""Company clients: our team verifies them; Sumsub only does the background check (AML screening and monitoring).
Its answer is shown but never approves or rejects. Sent only when Owner or Compliance presses the button. No network: a fake records every call."""

import hashlib
import hmac
import json
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from clients import company_aml, kyc_sumsub
from clients.models import AuditLog, Client, CompanyProfile
from clients.services import review_kyc
from clients.tests import make_owner
from core.models import ensure_roles

ENV = {"SUMSUB_APP_TOKEN": "prd:tok.en", "SUMSUB_SECRET_KEY": "sec-456", "SUMSUB_LEVEL_NAME": "CRM_LEVEL", "SUMSUB_COMPANY_LEVEL_NAME": "COMPANY_AML",
       "SUMSUB_WEBHOOK_SECRET": "hook-secret"}


class Fake:
    def __init__(self, review=None, status=201, body=b'{"id": "co-9"}'):
        self.calls, self.bodies, self.review, self.status, self.body = [], [], review or {}, status, body

    def __call__(self, method, uri, body, headers):
        self.calls.append((method, uri.split("?")[0], uri))
        self.bodies.append(body)
        assert headers["X-App-Access-Sig"] == __import__("clients.sumsub", fromlist=["x"]).sign("sec-456", headers["X-App-Access-Ts"], method, uri, body)
        if uri.startswith("/resources/applicants?"):
            return self.status, self.body
        if uri.endswith("/one"):
            return 200, json.dumps({"id": "co-9", "review": self.review}).encode()
        if uri.endswith("/applicants/-/levels"):
            return 200, json.dumps({"items": [{"name": "COMPANY_AML"}, {"name": "CRM_LEVEL"}]}).encode()
        return 200, b"{}"


NO_HITS = {"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "GREEN"}}
HITS = {"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "RED", "reviewRejectType": "FINAL", "clientComment": "Sanctions list match.", "rejectLabels": ["SANCTIONS"]}}


class CompanyAMLTests(TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        U = get_user_model()
        u = U.objects.create_user("acme@x.io", password="p" * 12, first_name="Ann", last_name="Co", email="acme@x.io")
        self.co = Client.objects.create(user=u, country="United Arab Emirates", entity_type="company", kyc_status="pending")
        self.profile = CompanyProfile.objects.create(client=self.co, company_name="Acme Trading LLC", registration_number="REG-123",
                                                     country_of_incorporation="United Arab Emirates", address="1 Palm Road, Dubai", business="Trading", website="acme.example")
        self.owner = make_owner(U.objects.create_user("boss", password="p" * 12, is_staff=True))
        ensure_roles()
        self.support = U.objects.create_user("help", password="p" * 12, is_staff=True)
        self.support.groups.add(Group.objects.get(name="Support"))
        self.url = reverse("staff_client_detail", args=[self.co.pk])
        company_aml.set_on(True)
        kyc_sumsub.set_on(True)

    def post(self, user, action, fake=None):
        self.client.force_login(user)
        with mock.patch("clients.sumsub._send", fake or Fake()):
            r = self.client.post(self.url, {"action": action}, follow=True)
        self.profile.refresh_from_db()
        return r

    def test_it_is_ready_only_with_the_company_level_in_env_and_the_switch(self):
        self.assertTrue(company_aml.enabled())
        with mock.patch.dict(os.environ, {"SUMSUB_COMPANY_LEVEL_NAME": ""}):
            self.assertFalse(company_aml.enabled())
            self.assertIn("SUMSUB_COMPANY_LEVEL_NAME", company_aml.problem())
        company_aml.set_on(False)
        self.assertFalse(company_aml.enabled())

    def test_sending_makes_a_company_applicant_on_the_company_level_with_the_registered_details_only(self):
        fake = Fake()
        self.post(self.owner, "company_aml_send", fake)
        self.assertEqual(self.profile.aml_applicant_id, "co-9")
        method, path, uri = fake.calls[0]
        self.assertIn("levelName=COMPANY_AML", uri)
        sent = json.loads(fake.bodies[0])
        self.assertEqual(sent["type"], "company")
        self.assertEqual(sent["externalUserId"], f"stg-company-{self.co.pk}")
        self.assertEqual(sent["info"]["companyInfo"], {"companyName": "Acme Trading LLC", "registrationNumber": "REG-123", "country": "ARE",
                                                        "legalAddress": "1 Palm Road, Dubai", "website": "acme.example"})
        self.assertNotIn("acme@x.io", json.dumps(sent))                                  # the login email is not sent
        self.assertEqual(fake.calls[1][1], "/resources/applicants/co-9/status/pending")
        self.assertEqual(self.profile.aml_review_status, "pending")
        self.assertTrue(AuditLog.objects.filter(action="sumsub_company_check_requested").exists())

    def test_the_answer_is_shown_and_never_approves_or_rejects_the_client(self):
        self.post(self.owner, "company_aml_send")
        r = self.post(self.owner, "company_aml_refresh", Fake(review=NO_HITS))
        self.assertEqual(self.profile.aml_answer, "GREEN")
        self.assertContains(r, "No hits (GREEN)")
        self.co.refresh_from_db()
        self.assertEqual(self.co.kyc_status, "pending")                                    # GREEN does not approve
        r = self.post(self.owner, "company_aml_refresh", Fake(review=HITS))
        self.assertEqual(self.profile.aml_answer, "RED")
        self.assertContains(r, "Hits or rejected (RED)")
        self.assertContains(r, "Sanctions list match.")
        self.assertContains(r, "The person or company is on a sanctions list.")              # the code in plain words
        self.co.refresh_from_db()
        self.assertEqual(self.co.kyc_status, "pending")                                    # RED does not reject either

    def test_our_team_can_still_approve_a_company_while_sumsub_identity_check_is_on(self):
        review_kyc(self.co, approve=True, reviewer=self.owner)                              # the person flow does not apply to companies
        self.co.refresh_from_db()
        self.assertEqual(self.co.kyc_status, "approved")
        self.assertFalse(kyc_sumsub.person_flow(self.co))

    def test_only_owner_or_compliance_can_send_and_nothing_goes_out_when_refused_or_off(self):
        fake = Fake()
        r = self.post(self.support, "company_aml_send", fake)
        self.assertContains(r, "Your role cannot do this")
        self.assertEqual(fake.calls, [])
        company_aml.set_on(False)
        r = self.post(self.owner, "company_aml_send", fake)
        self.assertContains(r, "company background check is off")
        self.assertEqual((fake.calls, self.profile.aml_applicant_id), ([], ""))

    def test_a_failure_is_written_on_the_company_and_in_the_log(self):
        r = self.post(self.owner, "company_aml_send", Fake(status=400, body=b'{"description": "Level not found"}'))
        self.assertContains(r, "Sending to Sumsub failed")
        self.assertIn("Level not found", self.profile.aml_note)
        self.assertEqual(self.profile.aml_applicant_id, "")
        self.assertTrue(AuditLog.objects.filter(action="sumsub_error").exists())

    def webhook(self, payload):
        body = json.dumps(payload).encode()
        digest = hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()
        return self.client.post(reverse("sumsub_webhook"), body, content_type="application/json",
                                HTTP_X_PAYLOAD_DIGEST=digest, HTTP_X_PAYLOAD_DIGEST_ALG="HMAC_SHA256_HEX")

    def test_the_webhook_updates_the_company_result_including_a_later_monitoring_hit_and_leaves_kyc_alone(self):
        self.post(self.owner, "company_aml_send")
        r = self.webhook({"type": "applicantReviewed", "applicantId": "co-9", "externalUserId": f"stg-company-{self.co.pk}",
                          "reviewStatus": "completed", "reviewResult": {"reviewAnswer": "GREEN"}})
        self.assertEqual(r.json()["result"], "GREEN")
        r = self.webhook({"type": "applicantReviewed", "applicantId": "co-9", "reviewStatus": "completed",
                          "reviewResult": HITS["reviewResult"]})                           # ongoing monitoring found something
        self.profile.refresh_from_db()
        self.co.refresh_from_db()
        self.assertEqual((self.profile.aml_answer, self.co.kyc_status), ("RED", "pending"))
        self.assertIn("SANCTIONS", self.profile.aml_note)
        self.assertTrue(AuditLog.objects.filter(action="sumsub_company_answer", detail__startswith="Hits").exists())

    def test_a_company_webhook_works_with_only_the_company_check_on_but_a_person_one_is_ignored(self):
        kyc_sumsub.set_on(False)
        self.post(self.owner, "company_aml_send")
        self.assertEqual(self.webhook({"applicantId": "co-9", "reviewStatus": "completed", "reviewResult": {"reviewAnswer": "GREEN"}}).json()["result"], "GREEN")
        person = Client.objects.create(user=get_user_model().objects.create_user("p@x.io", password="p" * 12), sumsub_applicant_id="app-1", kyc_status="pending")
        self.assertEqual(self.webhook({"applicantId": "app-1", "externalUserId": f"stg-client-{person.pk}", "reviewStatus": "completed",
                                       "reviewResult": {"reviewAnswer": "GREEN"}}).json()["result"], "ignored")
        person.refresh_from_db()
        self.assertEqual(person.kyc_status, "pending")

    def test_the_client_page_shows_the_company_box_and_not_the_person_box(self):
        self.client.force_login(self.owner)
        page = self.client.get(self.url)
        self.assertContains(page, 'id="company-aml"')
        self.assertContains(page, "Send to Sumsub for the background check")
        self.assertNotContains(page, "Decided automatically by Sumsub")

    def test_the_owner_page_switches_it_on_only_when_the_level_exists_in_sumsub(self):
        company_aml.set_on(False)
        self.client.force_login(self.owner)
        with mock.patch("clients.sumsub._send", Fake()):
            self.client.post(reverse("sumsub_company_settings"), {"action": "on"})
        self.assertTrue(company_aml.is_on())
        company_aml.set_on(False)
        with mock.patch.dict(os.environ, {"SUMSUB_COMPANY_LEVEL_NAME": "NOPE"}), mock.patch("clients.sumsub._send", Fake()):
            self.client.post(reverse("sumsub_company_settings"), {"action": "on"})
        self.assertFalse(company_aml.is_on())
        self.client.force_login(self.support)
        self.assertEqual(self.client.get(reverse("sumsub_company_settings")).status_code, 302)

    def test_the_company_sees_the_upload_form_and_submitting_does_not_start_sumsub(self):
        self.co.kyc_status = "not_started"
        self.co.save()
        self.client.force_login(self.co.user)
        fake = Fake()
        with mock.patch("clients.sumsub._send", fake):
            page = self.client.get(reverse("client_kyc"))
            self.assertContains(page, "enctype")
            self.assertNotContains(page, "Start the verification")
            from clients.services import submit_kyc
            try:
                submit_kyc(self.co, request=None)
            except Exception:
                pass                                                                      # missing documents may refuse; what matters is no call went out
        self.assertEqual(fake.calls, [])

    def test_a_person_with_the_same_setup_still_gets_the_sumsub_page(self):
        u = get_user_model().objects.create_user("pat@x.io", password="p" * 12, email="pat@x.io")
        Client.objects.create(user=u, country="India", phone="5551234", terms_accepted_at=__import__("django.utils.timezone", fromlist=["x"]).now())
        self.client.force_login(u)
        self.assertContains(self.client.get(reverse("client_kyc")), "Start the verification")
