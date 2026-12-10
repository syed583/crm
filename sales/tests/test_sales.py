from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.tests import make_owner
from core.models import Setting
from sales.models import Activity, AssignmentRule, Lead, ScoringRule, Stage, Task
from sales.services import LeadRuleError, convert_lead, create_lead, import_csv, move_stage, timeline

User = get_user_model()


class LeadTests(TestCase):
    def setUp(self):
        Stage.seed()
        self.owner = make_owner(User.objects.create_user("owner", password="o" * 12, is_staff=True))
        self.sales1 = User.objects.create_user("sales1", password="s" * 12, is_staff=True)
        self.sales2 = User.objects.create_user("sales2", password="s" * 12, is_staff=True)
        from django.contrib.auth.models import Group
        for u in (self.sales1, self.sales2):                    # staff need a role to use staff pages
            u.groups.add(Group.objects.get(name="Sales"))
        self.client.force_login(self.owner)

    def test_create_dedupe_assign_score(self):
        AssignmentRule.objects.create(country="India", user=self.sales1)
        AssignmentRule.objects.create(user=self.sales2)  # catch-all
        ScoringRule.objects.create(field="country", op="eq", value="India", points=20)
        ScoringRule.objects.create(field="has_phone", points=5)
        a, dup = create_lead({"first_name": "Raj", "email": "raj@x.io", "phone": "+91 98765 43210", "country": "India"}, source="web form")
        self.assertIsNone(dup)
        self.assertEqual((a.owner, a.score, a.stage.name, a.source), (self.sales1, 25, "New", "web form"))
        b, dup = create_lead({"first_name": "Lee", "email": "lee@x.io", "country": "Vietnam"})
        self.assertEqual(b.owner, self.sales2)
        # duplicate by phone digits, different formatting
        c, dup = create_lead({"first_name": "R", "phone": "0098765 43210"})
        self.assertEqual(dup, a)
        self.assertEqual(c.owner, a.owner)
        self.assertTrue(Activity.objects.filter(lead=a, type="system").exists())

    def test_stage_rule_requires_deposit_and_conversion(self):
        lead, _ = create_lead({"first_name": "Ana", "email": "ana@x.io", "country": "UAE"})
        funded = Stage.objects.get(name="Funded")
        with self.assertRaises(LeadRuleError):
            move_stage(lead, funded, actor=self.owner)
        move_stage(lead, Stage.objects.get(name="Contacted"), actor=self.owner)
        client = convert_lead(lead, actor=self.owner)
        self.assertEqual(client.email, "ana@x.io")
        self.assertEqual(client.user.first_name, "Ana")
        lead.refresh_from_db()
        self.assertEqual(lead.client, client)
        # same email again converts to the same client
        self.assertEqual(convert_lead(lead, actor=self.owner), client)
        items = timeline(client=client)
        self.assertTrue(any("Converted" in i["title"] for i in items))

    def test_pages_and_kanban_move(self):
        lead, _ = create_lead({"first_name": "Kim", "email": "kim@x.io"})
        for name in ("leads", "kanban", "lead_new", "lead_import", "tasks"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        r = self.client.get(reverse("lead_detail", args=[lead.pk]))
        self.assertContains(r, "Kim")
        stage = Stage.objects.get(name="Qualified")
        self.client.post(reverse("lead_move", args=[lead.pk]), {"stage": stage.pk})
        lead.refresh_from_db()
        self.assertEqual(lead.stage, stage)
        # log a call and a task from the lead page
        self.client.post(reverse("lead_detail", args=[lead.pk]), {"action": "activity", "type": "call", "direction": "out",
                                                                 "subject": "Intro call", "outcome": "interested", "duration_sec": 120})
        self.assertEqual(Activity.objects.filter(lead=lead, type="call").count(), 1)
        self.client.post(reverse("lead_detail", args=[lead.pk]), {"action": "task", "title": "Call back", "due_at": "2030-01-01T10:00",
                                                                 "assigned_to": self.owner.pk})
        t = Task.objects.get(lead=lead)
        self.client.post(reverse("task_done", args=[t.pk]))
        t.refresh_from_db()
        self.assertTrue(t.done)
        # sales role cannot open settings pages
        self.client.force_login(self.sales1)
        self.assertEqual(self.client.get(reverse("pipeline_settings")).status_code, 302)
        self.assertEqual(self.client.get(reverse("leads")).status_code, 200)

    def test_csv_import(self):
        csv_text = "Name,Email,Phone,Country,Source\nJohn Doe,john@x.io,+971500000001,UAE,expo\n,jane@x.io,,India,\n,,,,\n"
        res = import_csv(csv_text, actor=self.owner)
        self.assertEqual((res["created"], res["duplicates"], res["skipped"]), (2, 0, 1))
        self.assertEqual(Lead.objects.get(email="john@x.io").last_name, "Doe")
        r = self.client.post(reverse("lead_import"), {"file": SimpleUploadedFile("l.csv", csv_text.encode(), content_type="text/csv")})
        self.assertContains(r, "flagged as possible duplicates")
        self.assertEqual(Lead.objects.filter(email="john@x.io").count(), 2)
        self.assertIsNotNone(Lead.objects.filter(email="john@x.io").order_by("-pk").first().duplicate_of)

    def test_capture_api(self):
        r = self.client.post(reverse("lead_capture_api"), data='{"email": "api@x.io"}', content_type="application/json")
        self.assertEqual(r.status_code, 403)
        Setting.set("lead_api_key", "k123")                          # a short key is refused even when it is typed right
        r = self.client.post(reverse("lead_capture_api"), data='{"email": "api@x.io"}', content_type="application/json", headers={"X-API-Key": "k123"})
        self.assertEqual(r.status_code, 403)
        key = "k" * 30
        Setting.set("lead_api_key", key)
        r = self.client.post(reverse("lead_capture_api"), data='{"first_name": "Api", "email": "api@x.io", "utm_campaign": "dec", "consent_email": true}',
                             content_type="application/json", headers={"X-API-Key": key})
        self.assertEqual(r.status_code, 201)
        lead = Lead.objects.get(email="api@x.io")
        self.assertEqual((lead.source, lead.utm_campaign, lead.consent_email), ("web form", "dec", True))
        for _ in range(20):                                                # guessing the key is stopped after 20 wrong tries
            self.client.post(reverse("lead_capture_api"), data="{}", content_type="application/json", headers={"X-API-Key": "guess"})
        r = self.client.post(reverse("lead_capture_api"), data="{}", content_type="application/json", headers={"X-API-Key": key})
        self.assertEqual(r.status_code, 429)

    def test_registration_creates_pipeline_card(self):
        self.client.logout()
        self.client.post(reverse("register"), {"first_name": "New", "last_name": "Bie", "email": "n@x.io", "dial_code": "+91", "phone": "9800000000",
                                               "country": "India", "date_of_birth": "1988-01-01", "accept_terms": "on",
                                               "password1": "Very-strong-pass-123", "password2": "Very-strong-pass-123"})
        c = Client.objects.get(user__email="n@x.io")
        self.assertEqual(c.lead.source, "self registration")
        self.assertEqual(c.lead.stage.name, "New")
