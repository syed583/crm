"""Partners work inside the normal client portal: one login, one menu, a Partner (IB) link. The old partner addresses only forward."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from clients.models import Client
from ib.models import IBProfile

PASSWORD = "Very-strong-pass-123"


class PartnerInThePortalTests(TestCase):
    def user(self, email):
        u = get_user_model().objects.create_user(email, password=PASSWORD, email=email, first_name="Pat")
        return Client.objects.create(user=u, country="AE")

    def test_the_client_menu_has_the_partner_page_and_it_uses_the_same_layout(self):
        c = self.user("c@x.io")
        self.client.force_login(c.user)
        home = self.client.get(reverse("client_home"))
        self.assertContains(home, reverse("partner_home"))
        self.assertContains(home, "Partner (IB)")
        page = self.client.get(reverse("partner_home"))
        self.assertContains(page, "Apply to become a partner")
        self.assertContains(page, reverse("client_money"))            # the normal client menu is there
        self.assertNotContains(page, "Partner area")
        IBProfile.objects.create(client=c, code="PAT1", status="active")
        self.assertContains(self.client.get(reverse("partner_home")), "?ref=PAT1")

    def test_old_partner_addresses_forward_to_the_normal_ones(self):
        self.assertRedirects(self.client.get(reverse("partner_login")), reverse("login"), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("partner_join") + "?ref=boss1"), reverse("register") + "?ref=BOSS1", fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("partner_home")), reverse("login") + "?next=/partner/", fetch_redirect_response=False)
        self.user("p@x.io")
        self.client.post(reverse("login"), {"username": "p@x.io", "password": PASSWORD})
        self.assertRedirects(self.client.get(reverse("partner_password")), reverse("password_change"), fetch_redirect_response=False)

    def test_signing_up_with_a_partner_code_places_the_client_under_them(self):
        boss = IBProfile.objects.create(client=self.user("b@x.io"), code="BOSS1", status="active")
        data = {"first_name": "Sam", "last_name": "S", "email": "sam@x.io", "dial_code": "+971", "phone": "500000001", "country": "India",
                "date_of_birth": "1990-01-01", "password1": PASSWORD, "password2": PASSWORD, "accept_terms": "on", "referral_code": boss.code}
        self.client.post(reverse("register"), data)
        self.assertEqual(Client.objects.get(user__email="sam@x.io").referred_by, boss)
