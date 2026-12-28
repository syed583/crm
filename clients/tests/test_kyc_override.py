"""After Sumsub says RED: its reason is shown in plain words, and the Owner or Compliance can approve from our end with a written reason.
Before a RED, and for any other role, nobody on staff can approve (test_kyc_automatic keeps that rule)."""

import os
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients import kyc_sumsub
from clients.models import AuditLog, Client, Declaration
from clients.services import AccountRuleError, review_kyc
from clients.tests import make_owner
from clients.tests import test_kyc_sumsub as base
from clients.tests.test_kyc_automatic import Fake, GREEN
from core.models import ensure_roles

RED_LABELS = {"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "RED", "reviewRejectType": "FINAL", "clientComment": "The ID looks edited.",
                                                               "rejectLabels": ["FORGERY", "GRAPHIC_EDITOR", "SOMETHING_NEW"]}}
RED_ONLY_LABELS = {"reviewStatus": "completed", "reviewResult": {"reviewAnswer": "RED", "reviewRejectType": "RETRY", "rejectLabels": ["BAD_PROOF_OF_ADDRESS"]}}


class ExplainTests(TestCase):
    def test_sumsubs_comment_and_each_label_come_out_in_plain_words(self):
        got = kyc_sumsub.explain("The ID looks edited. [FORGERY, GRAPHIC_EDITOR, SOMETHING_NEW]", "FINAL")
        self.assertEqual(got["comment"], "The ID looks edited.")
        self.assertEqual([c["code"] for c in got["codes"]], ["FORGERY", "GRAPHIC_EDITOR", "SOMETHING_NEW"])
        self.assertIn("forged", got["codes"][0]["meaning"])
        self.assertEqual(got["codes"][2]["meaning"], "Something new.")                  # a label we have no sentence for is still readable
        self.assertIn("final", got["type_text"])

    def test_an_old_row_that_holds_only_codes_and_a_plain_comment_both_work(self):
        self.assertEqual([c["code"] for c in kyc_sumsub.explain("BAD_PROOF_OF_ADDRESS, LOW_QUALITY", "RETRY")["codes"]], ["BAD_PROOF_OF_ADDRESS", "LOW_QUALITY"])
        plain = kyc_sumsub.explain("The photo is blurry.", "RETRY")
        self.assertEqual((plain["comment"], plain["codes"]), ("The photo is blurry.", []))
        self.assertIn("fix it", plain["type_text"])
        self.assertEqual(kyc_sumsub.explain("", ""), {"comment": "", "type_text": "", "codes": []})

    def test_the_saved_note_keeps_the_comment_and_the_labels_within_255_characters(self):
        note = kyc_sumsub._reason({"clientComment": "x" * 400, "rejectLabels": ["FORGERY", "GRAPHIC_EDITOR"]})
        self.assertLessEqual(len(note), 255)
        self.assertTrue(note.endswith("[FORGERY, GRAPHIC_EDITOR]"))
        self.assertEqual(kyc_sumsub._reason({"rejectLabels": ["FORGERY"]}), "FORGERY")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), CRM_OCR_ENABLED=False)
class OverrideTests(TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, base.ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        kyc_sumsub.set_on(True)
        U = get_user_model()
        u = U.objects.create_user("amy@x.io", password="p" * 12, first_name="Amy", last_name="Lee", email="amy@x.io")
        self.amy = Client.objects.create(user=u, country="United Arab Emirates", phone="501234567", imported_from_mt5=True, terms_accepted_at=timezone.now())
        Declaration.objects.create(client=self.amy, occupation="Engineer", source_of_funds="salary", annual_income="under_25k", experience="none", tax_country="India")
        self.owner = make_owner(U.objects.create_user("boss", password="p" * 12, is_staff=True))
        ensure_roles()
        self.support = U.objects.create_user("help", password="p" * 12, is_staff=True)
        self.support.groups.add(Group.objects.get(name="Support"))
        self.url = reverse("staff_client_detail", args=[self.amy.pk])

    def red(self, review=RED_LABELS):
        self.client.force_login(self.amy.user)
        with mock.patch("clients.sumsub._send", Fake()):
            self.client.post(reverse("client_kyc"), {"action": "verify"})
        self.amy.refresh_from_db()
        with mock.patch("clients.sumsub._send", Fake(review=review)):
            kyc_sumsub.refresh(self.amy)
        self.amy.refresh_from_db()
        self.assertEqual((self.amy.sumsub_answer, self.amy.kyc_status), ("RED", "rejected"))

    def override(self, user, reason="Checked the passport on a video call"):
        self.client.force_login(user)
        r = self.client.post(self.url, {"action": "kyc_override", "override_reason": reason}, follow=True)
        self.amy.refresh_from_db()
        return r

    def test_the_staff_page_says_why_sumsub_rejected_in_plain_words_and_offers_the_override(self):
        self.red()
        self.client.force_login(self.owner)
        page = self.client.get(self.url)
        self.assertContains(page, 'id="sumsub-why"')
        self.assertContains(page, "The ID looks edited.")
        self.assertContains(page, "The document looks forged or altered.")
        self.assertContains(page, "it will not accept another try")
        self.assertContains(page, 'id="sumsub-override"')

    def test_the_owner_can_approve_after_a_red_with_a_reason_and_it_is_written_to_the_log(self):
        self.red()
        r = self.override(self.owner)
        self.assertContains(r, "KYC approved by staff although Sumsub said RED")
        self.assertEqual((self.amy.kyc_status, self.amy.kyc_reviewed_by), ("approved", self.owner))
        entry = AuditLog.objects.get(action="kyc_sumsub_override")
        self.assertEqual(entry.actor, self.owner)
        self.assertIn("looks edited", entry.detail)
        self.assertIn("video call", entry.detail)

    def test_a_later_red_from_sumsub_does_not_undo_the_staff_approval(self):
        self.red()
        self.override(self.owner)
        with mock.patch("clients.sumsub._send", Fake(review=RED_ONLY_LABELS)):
            kyc_sumsub.refresh(self.amy)
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "approved")
        self.assertTrue(AuditLog.objects.filter(action="sumsub_red_ignored").exists())
        self.assertEqual(kyc_sumsub.apply_review(self.amy, "completed", RED_ONLY_LABELS["reviewResult"]), "red, staff approval stands")

    def test_it_is_refused_without_a_reason_for_other_roles_and_before_any_red(self):
        self.red()
        self.override(self.owner, reason="ok")
        self.assertEqual(self.amy.kyc_status, "rejected")                              # a one-word reason is not a reason
        r = self.override(self.support)
        self.assertContains(r, "Your role cannot do this")
        self.assertEqual(self.amy.kyc_status, "rejected")
        with self.assertRaises(AccountRuleError):
            review_kyc(self.amy, approve=True, reviewer=None, reason="long enough reason", override=True)

    def test_without_a_sumsub_red_there_is_no_override(self):
        self.client.force_login(self.amy.user)
        with mock.patch("clients.sumsub._send", Fake()):
            self.client.post(reverse("client_kyc"), {"action": "verify"})
        self.amy.refresh_from_db()
        r = self.override(self.owner)
        self.assertContains(r, "answer is RED")
        self.assertEqual(self.amy.kyc_status, "pending")

    def test_the_kyc_queue_lists_clients_rejected_by_sumsub_with_the_reason(self):
        self.red(RED_ONLY_LABELS)
        self.client.force_login(self.owner)
        page = self.client.get(reverse("staff_kyc_queue"))
        self.assertContains(page, 'id="kyc-red"')
        self.assertContains(page, "BAD_PROOF_OF_ADDRESS")
        self.assertContains(page, "proof of address is not acceptable")
        self.override(self.owner)
        self.assertNotContains(self.client.get(reverse("staff_kyc_queue")), 'id="kyc-red"')


class AdminStatusTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True, is_superuser=True))
        self.client.force_login(self.owner)

    def test_the_database_admin_start_page_shows_payments_and_sumsub_on_or_off(self):
        from core import gateways
        gateways.set_on("rameepay", False)
        kyc_sumsub.set_on(False)
        page = self.client.get("/admin/")
        self.assertContains(page, 'id="ops-status"')
        self.assertNotContains(page, 'id="nav-sidebar"')                         # the start page has no second sidebar, as Django's own
        self.assertContains(page, "RameePay India (INR)")
        self.assertContains(page, "0 of 4 on")
        self.assertContains(page, "Sumsub identity check")
        self.assertContains(page, "OFF")

    def test_a_gateway_that_is_on_but_not_set_up_says_why_instead_of_on(self):
        from core import gateways
        gateways.set_on("xlink_vnd", True)
        page = self.client.get("/admin/")
        self.assertContains(page, "ON, NOT READY")

    def test_the_client_admin_page_shows_sumsubs_reason_in_plain_words(self):
        u = get_user_model().objects.create_user("zed@x.io", password="p" * 12, first_name="Zed", last_name="Q", email="zed@x.io")
        c = Client.objects.create(user=u, country="India", sumsub_applicant_id="a1", sumsub_answer="RED", sumsub_reject_type="FINAL",
                                  sumsub_note="The ID looks edited. [FORGERY]")
        page = self.client.get(f"/admin/clients/client/{c.pk}/change/")
        self.assertContains(page, "The document looks forged or altered.")
        self.assertContains(page, "Open in the CRM")
