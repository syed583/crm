from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from clients.models import Client

GOOD = {"first_name": "Sam", "last_name": "Lee", "email": "Sam.Lee@Example.com", "dial_code": "+65", "phone": "8123 4567", "country": "Singapore",
        "date_of_birth": "1995-03-03", "password1": "Very-strong-pass-123", "password2": "Very-strong-pass-123", "accept_terms": "on"}


class SignupTests(TestCase):
    def test_signup_normalises_and_logs_in_with_email(self):
        r = self.client.post(reverse("register"), GOOD, follow=True)
        self.assertContains(r, "Welcome, Sam")
        c = Client.objects.get(user__email="sam.lee@example.com")
        self.assertEqual((c.user.username, c.phone, c.country), ("sam.lee@example.com", "+6581234567", "Singapore"))
        self.client.logout()
        self.assertTrue(self.client.login(username="sam.lee@example.com", password="Very-strong-pass-123"))
        self.client.logout()
        self.assertTrue(self.client.login(username="SAM.LEE@example.com", password="Very-strong-pass-123"))

    def test_rules(self):
        r = self.client.post(reverse("register"), {**GOOD, "accept_terms": ""})
        self.assertContains(r, "This field is required")
        r = self.client.post(reverse("register"), {**GOOD, "date_of_birth": "2015-01-01"})
        self.assertContains(r, "at least 18")
        r = self.client.post(reverse("register"), {**GOOD, "password2": "different"})
        self.assertContains(r, "do not match")
        r = self.client.post(reverse("register"), {**GOOD, "country": "Atlantis"})
        self.assertContains(r, "Select a valid choice")
        self.client.post(reverse("register"), GOOD, follow=True)
        self.client.logout()
        r = self.client.post(reverse("register"), GOOD)
        self.assertContains(r, "already exists")

    def test_home_layout_boxes(self):
        from promotions.models import PromoCard
        PromoCard.objects.create(title="30% welcome credit", text="On your first deposit", badge="30% BONUS", button_link="/client/money/")
        self.client.post(reverse("register"), GOOD, follow=True)
        r = self.client.get(reverse("client_home"))
        for text in ("Deposit", "Withdraw", "Support", "Claim", "Verify to open a real account", "Open demo account", "Real account (after KYC)", "30% welcome credit", "Social trading", "PAMM funds", "Competitions"):
            self.assertContains(r, text)
