"""The old CRM's email templates: read from JSON, kept as written, filled in safely, edited by the Owner. Nothing is sent."""

import json
import os
import tempfile

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from clients.tests import make_owner
from core import email_templates as et
from core.models import EmailTemplate

OLD = [
    {"_id": {"$oid": "65a1"}, "type": "welcome", "name": "Welcome Email", "subject": "Welcome {{name}}!", "body": '<p class="x" data-a="1">Hello {{name}}, your code is {{code}}</p>', "isActive": True},
    {"type": "reset", "subject": "Reset", "body": "<p>Link</p>", "isActive": False},
    {"type": "broken", "subject": "No body"},
    "not an object",
]


class EmailTemplateTests(TestCase):
    def folder(self, **files):
        d = tempfile.mkdtemp()
        for name, data in files.items():
            with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
                fh.write(data if isinstance(data, str) else json.dumps(data))
        return d

    def test_import_keeps_names_subjects_and_text_and_reports_what_could_not_be_mapped(self):
        r = et.import_templates(self.folder(**{"a.json": OLD, "b.json": "{ not json"}))
        self.assertEqual((sorted(r["added"]), r["updated"]), (["reset", "welcome"], []))
        self.assertEqual(len(r["problems"]), 3)
        self.assertTrue(any("broken" not in p and "missing body" in p for p in r["problems"]))
        self.assertTrue(any("not valid JSON" in p for p in r["problems"]))
        welcome = EmailTemplate.objects.get(type="welcome")
        self.assertEqual((welcome.name, welcome.subject, welcome.is_active), ("Welcome Email", "Welcome {{name}}!", True))
        self.assertIn('class="x" data-a="1"', welcome.body)                                  # the stored text is not tidied
        self.assertEqual(EmailTemplate.objects.get(type="reset").name, "reset")              # no name: the type is used
        self.assertFalse(EmailTemplate.objects.get(type="reset").is_active)
        again = et.import_templates(self.folder(**{"a.json": OLD}))
        self.assertEqual((again["added"], sorted(again["updated"])), ([], ["reset", "welcome"]))
        self.assertEqual(EmailTemplate.objects.count(), 2)

    def test_dry_run_changes_nothing_and_other_json_shapes_are_read(self):
        wrapped = {"templates": [{"key": "otp", "title": "Code", "html": "<b>{{otp}}</b>", "emailSubject": "Your code"}]}
        r = et.import_templates(self.folder(**{"w.json": wrapped}), dry_run=True)
        self.assertEqual(r["added"], ["otp"])
        self.assertEqual(EmailTemplate.objects.count(), 0)
        et.import_templates(self.folder(**{"w.json": wrapped}))
        self.assertEqual(EmailTemplate.objects.get(type="otp").subject, "Your code")

    def test_rendering_fills_values_escapes_them_and_wraps_the_mail(self):
        et.import_templates(self.folder(**{"a.json": OLD}))
        subject, body = et.render("welcome", {"name": "Ann <script>", "code": 7})
        self.assertEqual(subject, "Welcome Ann <script>!")                                  # a subject is plain text
        self.assertIn("Hello Ann &lt;script&gt;, your code is 7", body)
        self.assertNotIn("class=", body)
        self.assertTrue(body.startswith('<div style="max-width: 600px'))
        self.assertIn("your code is </p>", et.render("welcome", {"name": "A"})[1].replace("your code is  ", "your code is "))   # a missing value is empty
        with self.assertRaises(LookupError):
            et.render("reset")                                                              # switched off

    def test_send_goes_out_by_email_only_when_called(self):
        et.import_templates(self.folder(**{"a.json": OLD}))
        self.assertEqual(len(mail.outbox), 0)
        et.send("welcome", "x@x.io", {"name": "Ann", "code": 1})
        self.assertEqual((len(mail.outbox), mail.outbox[0].subject, mail.outbox[0].alternatives[0][0].count("Ann")), (1, "Welcome Ann!", 1))

    def test_attachments_and_the_client_record(self):
        from clients.models import AuditLog, Client
        et.import_templates(self.folder(**{"a.json": OLD}))
        client = Client.objects.create(user=get_user_model().objects.create_user("cc@x.io", email="cc@x.io", password="p" * 12), country="AE")
        et.send("welcome", "cc@x.io", {"name": "Cy"}, client=client, attachments=[("../../etc/statement.pdf", b"%PDF-1.4 test", "application/pdf")])
        sent = mail.outbox[0]
        self.assertEqual([(a[0], a[2]) for a in sent.attachments], [("statement.pdf", "application/pdf")])   # a path in the name is cut off
        self.assertTrue(AuditLog.objects.filter(action="email_sent", client=client, detail__startswith="welcome:").exists())
        with self.assertRaises(ValueError):
            et.send("welcome", "cc@x.io", attachments=[("big.bin", b"x" * 5_000_001, "application/octet-stream")])
        with self.assertRaises(ValueError):
            et.send("welcome", "cc@x.io", attachments=[("a.txt", b"x", "text/plain")] * 6)
        self.assertEqual(len(mail.outbox), 1)
        failing = [("n.txt", b"x", "text/plain")]
        with self.assertRaises(LookupError):
            et.send("nothing_here", "cc@x.io", attachments=failing, client=client)
        self.assertEqual(AuditLog.objects.filter(action="email_sent").count(), 1)                           # a failed send is not recorded

    def test_the_owner_can_upload_edit_and_preview_and_nobody_else_can(self):
        owner = make_owner(get_user_model().objects.create_user("owner", password="s" * 12, is_staff=True))
        self.client.force_login(owner)
        up = SimpleUploadedFile("old.json", json.dumps(OLD).encode(), content_type="application/json")
        r = self.client.post(reverse("email_templates"), {"files": up}, follow=True)
        self.assertContains(r, "2 template(s) added")
        self.assertContains(r, "Could not map")
        self.assertContains(r, "Welcome Email")
        t = EmailTemplate.objects.get(type="welcome")
        page = self.client.get(reverse("email_template_edit", args=[t.pk]))
        self.assertContains(page, "[name]")                                                  # the preview names each value
        self.client.post(reverse("email_template_edit", args=[t.pk]), {"name": "Hello", "subject": "Hi {{name}}", "body": "<p>x</p>", "is_active": "on"})
        t.refresh_from_db()
        self.assertEqual((t.name, t.subject), ("Hello", "Hi {{name}}"))
        self.assertEqual(len(mail.outbox), 0)
        sales = get_user_model().objects.create_user("sales", password="s" * 12, is_staff=True)
        self.client.force_login(sales)
        self.assertNotEqual(self.client.get(reverse("email_templates")).status_code, 200)


class CheckLaunchTests(TestCase):
    def run_check(self, **settings_override):
        from io import StringIO
        from django.core.management import call_command
        from django.test import override_settings
        out = StringIO()
        with override_settings(**settings_override):
            try:
                call_command("check_launch", "--no-database", stdout=out)
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()

    def test_it_fails_while_developer_mode_is_on_and_never_prints_a_secret(self):
        from django.conf import settings
        code, text = self.run_check(DEBUG=True, SECRET_KEY="a-test-secret-value-that-must-never-be-printed-123456")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  Developer mode is off", text)
        self.assertNotIn("must-never-be-printed", text)
        self.assertNotIn(settings.MAILERS.get("default", {}).get("OPTIONS", {}).get("password", "x" * 9), text)

    def test_the_lines_it_can_confirm_are_ok(self):
        code, text = self.run_check(DEBUG=False, SECRET_KEY="k" * 50, ALLOWED_HOSTS=["crm.example.com"], CSRF_TRUSTED_ORIGINS=["https://crm.example.com"],
                                    DEFAULT_FROM_EMAIL="A <a@example.com>", PUBLIC_URL="https://crm.example.com")
        self.assertIn("OK    A private secret key is set", text)
        self.assertIn("OK    The CRM's web address is allowed", text)
        self.assertIn("OK    The https address is trusted", text)
        self.assertIn("OK    The sender address is set", text)
