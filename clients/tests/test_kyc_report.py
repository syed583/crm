"""kyc_report: read-only numbers on Sumsub versus manual review and on who was approved by hand."""

from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from clients.models import AuditLog, Client, KYCDocument

User = get_user_model()


def make(name, kyc="not_started", applicant="", answer="", reviewer=None, docs=False, imported=False):
    user = User.objects.create_user(f"{name}@x.io", email=f"{name}@x.io", first_name=name.title(), password="p" * 12)
    c = Client.objects.create(user=user, country="AE", kyc_status=kyc, sumsub_applicant_id=applicant, sumsub_answer=answer,
                              kyc_reviewed_by=reviewer, kyc_reviewed_at=timezone.now() if kyc in ("approved", "rejected") else None,
                              imported_from_mt5=imported)
    if docs:
        KYCDocument.objects.create(client=c, doc_type="passport", original_name="p.png")
    return c


class KYCReportTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("reviewer", password="s" * 12, is_staff=True)
        # on Sumsub
        self.auto = make("auto", "approved", "app1", "GREEN")                                       # approved by Sumsub alone
        self.after = make("after", "approved", "app2", "GREEN", reviewer=self.staff)                # staff clicked after GREEN
        self.red = make("red", "rejected", "app3", "RED")
        self.waiting = make("waiting", "pending", "app4", docs=True)
        # manual review
        self.hand = make("hand", "approved", reviewer=self.staff, docs=True)                        # approved by hand, never on Sumsub
        self.hand_red = make("handred", "approved", "app5", "RED", reviewer=self.staff)             # approved by hand although Sumsub said RED
        self.old = make("old", "approved", imported=True)                                           # approved with no reviewer on record
        self.pending = make("pending", "pending", docs=True)
        self.none = make("none")

    def run_report(self, *args):
        out = StringIO()
        call_command("kyc_report", *args, stdout=out)
        return out.getvalue()

    def test_counts_on_sumsub_and_on_manual_review(self):
        text = self.run_report()
        self.assertIn("Clients (staff logins left out): 9", text)
        self.assertIn("ON SUMSUB (an applicant exists there): 5", text)
        self.assertIn("Sumsub GREEN: 2", text)
        self.assertIn("Sumsub RED: 2", text)
        self.assertIn("Sumsub no answer yet: 1", text)
        self.assertIn("ON MANUAL REVIEW (never sent to Sumsub): 4", text)
        self.assertIn("uploaded documents: 2   no documents at all: 2", text)
        self.assertIn("Created by the MT5 import, not by signing up: 1", text)

    def test_who_was_approved_by_hand(self):
        text = self.run_report()
        self.assertIn("APPROVED: 5", text)
        self.assertIn("approved automatically by Sumsub GREEN: 1", text)
        self.assertIn("approved by a staff member after Sumsub GREEN: 1", text)
        self.assertIn("approved WITHOUT a Sumsub GREEN (by hand or by the system): 3", text)
        listed = text.split("Manually approved clients")[1]
        for c in (self.hand, self.hand_red, self.old):
            self.assertIn(f"     {c.pk} | ", listed)
        for c in (self.auto, self.after):                                                           # Sumsub-backed ones are not in the list
            self.assertNotIn(f"     {c.pk} | ", listed)
        self.assertIn("reviewer | not on Sumsub", listed)
        self.assertIn("reviewer | RED", listed)
        self.assertIn("no reviewer on record", listed)

    def test_it_changes_nothing_and_prints_no_names_or_emails(self):
        before = (list(Client.objects.values_list("pk", "kyc_status", "sumsub_answer")), AuditLog.objects.count())
        text = self.run_report()
        self.assertEqual((list(Client.objects.values_list("pk", "kyc_status", "sumsub_answer")), AuditLog.objects.count()), before)
        self.assertIn("Nothing was changed.", text)
        for word in ("x.io", "Hand", "Auto", "Waiting"):
            self.assertNotIn(word, text)

    def test_the_list_can_be_shortened(self):
        text = self.run_report("--list", "1")
        self.assertIn("... and 2 more (use --list 3)", text)
