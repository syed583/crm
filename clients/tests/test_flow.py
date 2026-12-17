"""Register -> KYC -> accounts, on the fake MT5 backend. No server needed."""

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from clients.tests import make_owner
from django.test import TestCase, override_settings
from django.urls import reverse

from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption, MT5Group, ProductTier
from mt5.tests.test_importer import SAMPLE

from clients.models import AuditLog, Client, TradingAccount, Declaration
from clients.services import AccountRuleError, open_account

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


@override_settings(CRM_MT5_FAKE="1", MEDIA_ROOT="C:/Users/initi/AppData/Local/Temp/forex-crm-test-media")
class ClientFlowTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.gold = ProductTier.objects.create(name="Gold")
        self.lev100 = LeverageOption.objects.create(value=100)
        self.lev500 = LeverageOption.objects.create(value=500)
        live = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        live.product, live.kind, live.open_for_new_accounts, live.default_leverage = self.gold, "live", True, self.lev100
        live.save()
        demo = GroupMapping.objects.get(group__name=SAMPLE["groups"][1]["name"])
        demo.kind, demo.open_for_new_accounts = "demo", True
        demo.save()
        self.live, self.demo = live, demo
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))

    def register(self, username="alice"):
        r = self.client.post(reverse("register"), {
            "first_name": "Alice", "last_name": "Trader", "email": f"{username}@example.com",
            "dial_code": "+971", "phone": "500000000", "country": "United Arab Emirates", "date_of_birth": "1990-05-05",
            "password1": "Very-strong-pass-123", "password2": "Very-strong-pass-123", "accept_terms": "on",
        }, follow=True)
        self.assertEqual(r.status_code, 200)
        self.register_response = r                      # a new client lands on the page that shows the new demo account's login
        return Client.objects.get(user__email=f"{username}@example.com")

    def test_register_creates_client_and_logs_in(self):
        client = self.register()
        self.assertEqual(client.phone, "+971500000000")
        self.assertEqual(client.user.username, "alice@example.com")
        self.assertFalse(client.user.is_staff)
        self.assertEqual(client.kyc_status, Client.KYC.NOT_STARTED)
        r = self.client.get(reverse("client_home"))
        self.assertContains(r, "Welcome, Alice")
        self.assertContains(r, "Open real account")
        # clients cannot reach staff pages
        self.assertEqual(self.client.get(reverse("group_mapping")).status_code, 302)
        self.assertEqual(self.client.get(reverse("staff_clients")).status_code, 302)
        self.assertEqual(self.client.get(reverse("staff_client_detail", args=[client.pk])).status_code, 302)

    def test_demo_and_live_without_kyc_because_only_withdrawal_needs_it(self):
        client = self.register()
        # signing up already opened the client's one demo account and showed its login
        self.assertContains(self.register_response, "Copy these details now")
        acc = TradingAccount.objects.get(client=client)
        self.assertEqual((acc.kind, acc.backend, acc.login >= 900001), ("demo", "fake", True))
        # credentials are shown once only
        r = self.client.get(reverse("client_account_created", args=[acc.pk]), follow=True)
        self.assertContains(r, "shown once already")
        self.assertTrue(AuditLog.objects.filter(action="credentials_shown", account=acc).exists())
        # a real account opens without verification (deposits work); withdrawals still need approved KYC
        self.assertEqual(client.kyc_status, "not_started")
        r = self.client.get(reverse("client_open_account", args=["live"]))
        self.assertEqual(r.status_code, 200)
        account, _ = open_account(client, self.live, self.lev100, "live")
        self.assertEqual((account.kind, client.can_open_live), ("live", True))

    def test_kyc_upload_submit_review_then_live_account(self):
        client = self.register()
        # consent required on first upload
        r = self.client.post(reverse("client_kyc"), {"doc_type": "passport",
                             "file": SimpleUploadedFile("p.png", PNG, content_type="image/png")})
        self.assertContains(r, "Consent is required")
        r = self.client.post(reverse("client_kyc"), {"doc_type": "passport", "consent": "on",
                             "file": SimpleUploadedFile("p.png", PNG, content_type="image/png")}, follow=True)
        self.assertContains(r, "Passport uploaded")
        r = self.client.post(reverse("client_kyc"), {"doc_type": "selfie",
                             "file": SimpleUploadedFile("s.exe", b"MZ", content_type="application/octet-stream")})
        self.assertContains(r, "Upload a JPEG, PNG or PDF")
        r = self.client.post(reverse("client_kyc"), {"submit_for_review": "1"}, follow=True)
        self.assertContains(r, "Still needed: proof of address")            # nothing goes to the team half done
        photo = lambda name: SimpleUploadedFile(name, PNG, content_type="image/png")
        Declaration.objects.create(client=client, occupation="x", source_of_funds="salary", annual_income="under_25k", experience="none", tax_country="India")
        self.client.post(reverse("client_kyc"), {"doc_type": "proof_of_address", "file": photo("a.png")})
        self.client.post(reverse("client_kyc"), {"doc_type": "bank_statement", "file": photo("b.png")})
        r = self.client.post(reverse("client_kyc"), {"section": "face", "face_front": photo("1.png")}, follow=True)
        self.assertContains(r, "A photo is missing")
        faces = {f"face_{p}": photo(f"{p}.png") for p in ("front", "left", "right", "up", "down")}
        r = self.client.post(reverse("client_kyc"), {"section": "face", **faces}, follow=True)
        client.refresh_from_db()
        self.assertEqual(client.kyc_status, Client.KYC.PENDING)     # the last part sends it by itself
        self.assertContains(r, "We are reviewing your documents")
        self.assertNotContains(r, "Upload my ID")
        self.assertContains(self.client.get(reverse("client_home")), "We will get back to you soon")
        self.assertIsNotNone(client.biometric_consent_at)

        # staff reviews
        self.client.logout()
        self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_kyc_queue"))
        self.assertContains(r, "Alice Trader")
        r = self.client.post(reverse("staff_client_detail", args=[client.pk]),
                             {"action": "review_kyc", "kyc-decision": "reject", "kyc-reason": ""})
        self.assertContains(r, "Give the client a reason")
        r = self.client.post(reverse("staff_client_detail", args=[client.pk]),
                             {"action": "review_kyc", "kyc-decision": "approve"}, follow=True)
        client.refresh_from_db()
        self.assertTrue(client.kyc_approved)
        self.assertEqual(client.kyc_reviewed_by, self.staff)
        # document download is staff only and logged
        doc = client.documents.first()
        r = self.client.get(reverse("staff_document", args=[doc.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action="kyc_document_viewed", client=client).exists())

        # staff opens a live account for the client; credentials shown once
        r = self.client.post(reverse("staff_client_detail", args=[client.pk]),
                             {"action": "open_live", "live-mapping": self.live.pk, "live-leverage": self.lev100.pk}, follow=True)
        self.assertContains(r, "One-time credentials")
        acc = TradingAccount.objects.get(client=client, kind="live")
        self.assertEqual((acc.product, acc.leverage, acc.created_by), (self.gold, 100, self.staff))
        r = self.client.get(reverse("staff_client_detail", args=[client.pk]))
        self.assertNotContains(r, "One-time credentials")

        # client logs in, opens a second live account at another leverage, resets password
        self.client.logout()
        self.client.login(username="alice@example.com", password="Very-strong-pass-123")
        r = self.client.post(reverse("client_open_account", args=["live"]),
                             {"mapping": self.live.pk, "leverage": self.lev500.pk}, follow=True)
        self.assertContains(r, "Copy these details now")
        self.assertEqual(client.accounts.filter(kind="live").count(), 2)
        r = self.client.post(reverse("client_account_reset_password", args=[acc.pk]), {"which": "main"})
        self.assertContains(r, "New trading password")
        self.assertTrue(AuditLog.objects.filter(action="password_reset", account=acc, actor=client.user).exists())
        # refresh balance from the (fake) server
        r = self.client.post(reverse("client_account_refresh", args=[acc.pk]), follow=True)
        acc.refresh_from_db()
        self.assertEqual(acc.last_balance, 0.0)
        self.assertIsNotNone(acc.last_synced_at)

    def test_closed_group_is_refused(self):
        self.demo.open_for_new_accounts = False                      # closed before signing up: the new client gets no demo account
        self.demo.save()
        client = self.register()
        self.assertFalse(client.accounts.exists())
        r = self.client.get(reverse("client_open_account", args=["demo"]))
        self.assertContains(r, "No demo account type is available")
        with self.assertRaises(AccountRuleError):
            open_account(client, self.demo, self.lev100, "demo")

    def test_a_client_can_open_only_one_demo_account(self):
        client = self.register()
        self.client.post(reverse("client_open_account", args=["demo"]), {"mapping": self.demo.pk, "leverage": self.lev500.pk})
        first = TradingAccount.objects.get(client=client, kind="demo")
        self.assertNotContains(self.client.get(reverse("client_home")), "Open demo account")      # the button is gone
        r = self.client.get(reverse("client_open_account", args=["demo"]), follow=True)
        self.assertContains(r, f"You already have a demo account ({first.login})")
        self.client.post(reverse("client_open_account", args=["demo"]), {"mapping": self.demo.pk, "leverage": self.lev500.pk})
        self.assertEqual(TradingAccount.objects.filter(client=client, kind="demo").count(), 1)

    def test_other_clients_accounts_are_hidden(self):
        self.register("alice")
        self.client.logout()
        bob = self.register("bob")
        r = self.client.post(reverse("client_open_account", args=["demo"]),
                             {"mapping": self.demo.pk, "leverage": self.lev500.pk}, follow=True)
        acc = TradingAccount.objects.get(client=bob)
        self.client.logout()
        self.client.login(username="alice@example.com", password="Very-strong-pass-123")
        self.assertEqual(self.client.post(reverse("client_account_reset_password", args=[acc.pk]), {"which": "main"}).status_code, 404)


class PasswordTests(TestCase):
    def test_generated_passwords_meet_mt5_rules(self):
        from mt5.manager_service import generate_password
        for _ in range(50):
            p = generate_password()
            self.assertGreaterEqual(len(p), 12)
            self.assertTrue(any(c.isupper() for c in p) and any(c.islower() for c in p) and any(c.isdigit() for c in p))
