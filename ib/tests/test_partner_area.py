"""The partner area has its own links; the client area says nothing about partners."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from clients.models import Client
from ib.models import IBProfile

PASSWORD = "Very-strong-pass-123"


class PartnerAreaTests(TestCase):
    def user(self, email):
        u = get_user_model().objects.create_user(email, password=PASSWORD, email=email, first_name="Pat")
        return Client.objects.create(user=u, country="AE")

    def test_client_area_says_nothing_about_partners(self):
        self.client.force_login(self.user("c@x.io").user)
        for name in ("client_home", "client_profile", "client_wallet"):
            page = self.client.get(reverse(name)).content.decode().lower()
            self.assertNotIn("partner", page, name)
        self.client.logout()
        for name in ("login", "register"):
            self.assertNotIn("partner", self.client.get(reverse(name)).content.decode().lower(), name)

    def test_partner_links(self):
        r = self.client.get(reverse("partner_home"))
        self.assertRedirects(r, reverse("partner_login") + "?next=/partner/")
        self.assertContains(self.client.get(reverse("partner_login")), "Become a partner")
        self.user("p@x.io")
        r = self.client.post(reverse("partner_login"), {"username": "p@x.io", "password": PASSWORD})
        self.assertRedirects(r, reverse("partner_home"))
        page = self.client.get(reverse("partner_home"))
        self.assertContains(page, f'name="next" value="{reverse("partner_login")}"')
        out = self.client.post(reverse("logout"), {"next": reverse("partner_login")})
        self.assertRedirects(out, reverse("partner_login"))
        self.assertContains(page, "Apply to become a partner")
        self.assertNotContains(page, "Copy trading")          # no client menu here
        self.assertNotContains(page, reverse("client_money"))

    def test_new_partner_signs_up_under_another(self):
        boss = IBProfile.objects.create(client=self.user("b@x.io"), code="BOSS1", status="active")
        data = {"first_name": "Sam", "last_name": "S", "email": "sam@x.io", "dial_code": "+971", "phone": "500000001", "country": "India",
                "date_of_birth": "1990-01-01", "password1": PASSWORD, "password2": PASSWORD, "accept_terms": "on", "ref": boss.code}
        r = self.client.post(reverse("partner_join"), data)
        self.assertRedirects(r, reverse("partner_home"))
        self.assertEqual(Client.objects.get(user__email="sam@x.io").referred_by, boss)
