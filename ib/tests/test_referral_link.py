"""A partner shares one link; whoever opens it and registers is linked to the partner automatically. No code box on the sign-up page."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.tests import make_owner
from ib.models import IBProfile

PASSWORD = "Very-strong-pass-123"


def signup(email="new@x.io", **extra):
    return {"first_name": "New", "last_name": "Person", "email": email, "dial_code": "+971", "phone": "500000009", "country": "India",
            "date_of_birth": "1990-01-01", "password1": PASSWORD, "password2": PASSWORD, "accept_terms": "on", **extra}


class ReferralLinkTests(TestCase):
    def setUp(self):
        u = get_user_model().objects.create_user("boss@x.io", password=PASSWORD, email="boss@x.io", first_name="Boris")
        self.boss_client = Client.objects.create(user=u, country="AE")
        self.ib = IBProfile.objects.create(client=self.boss_client, code="BOSS1", status="active")

    def test_the_partner_page_gives_a_link_to_share_not_a_code(self):
        self.client.force_login(self.boss_client.user)
        r = self.client.get(reverse("partner_home"))
        self.assertEqual(r.context["link"], "http://testserver/r/BOSS1/")
        for text in ('value="http://testserver/r/BOSS1/"', "Copy link", "WhatsApp", "Telegram", "Email", "linked to you automatically"):
            self.assertContains(r, text)
        self.assertNotContains(r, "IB code")
        self.assertNotContains(r, "enters your code")

    def test_every_script_on_the_partner_page_is_valid_so_the_copy_button_works(self):
        """The share line once had its text unquoted: a syntax error that stopped the whole script, so Copy link did nothing."""
        import os, re, shutil, subprocess, tempfile
        self.client.force_login(self.boss_client.user)
        html = self.client.get(reverse("partner_home")).content.decode()
        self.assertIn('text: "Open your trading account with', html)
        self.assertIn("copybtn", html)
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed here; the quoted text above is the part that broke")
        for i, code in enumerate(re.findall(r"<script>(.*?)</script>", html, re.S)):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, f"s{i}.js")
                open(path, "w", encoding="utf-8").write(code)
                done = subprocess.run([node, "--check", path], capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr[:400])

    @override_settings(PUBLIC_URL="https://stox50.ai/")
    def test_the_link_uses_the_public_address_when_it_is_set(self):
        self.client.force_login(self.boss_client.user)
        self.assertEqual(self.client.get(reverse("partner_home")).context["link"], "https://stox50.ai/r/BOSS1/")

    def test_a_partner_who_is_not_active_has_no_link_yet(self):
        IBProfile.objects.filter(pk=self.ib.pk).update(status="pending")
        self.client.force_login(self.boss_client.user)
        r = self.client.get(reverse("partner_home"))
        self.assertContains(r, "Your link activates once we approve the application.")
        self.assertNotContains(r, "/r/BOSS1/")

    def test_staff_see_the_full_link_with_a_copy_button(self):
        staff = make_owner(get_user_model().objects.create_user("staff", password=PASSWORD, is_staff=True))
        self.client.force_login(staff)
        r = self.client.get(reverse("staff_ib_detail", args=[self.ib.pk]))
        self.assertContains(r, 'value="http://testserver/r/BOSS1/"')

    def test_the_short_link_opens_sign_up_with_no_code_box(self):
        r = self.client.get(reverse("referral_link", args=["boss1"]), follow=True)
        self.assertRedirects(r, reverse("register") + "?ref=BOSS1")
        self.assertContains(r, "You are joining through your partner Boris")
        self.assertNotContains(r, "referral")
        self.assertNotContains(r, 'name="referral_code"')
        self.assertEqual(self.client.session["ref"], "BOSS1")

    def test_signing_up_after_the_link_puts_the_client_under_the_partner_with_nothing_typed(self):
        self.client.get(reverse("referral_link", args=["BOSS1"]))
        self.client.get(reverse("register") + "?ref=BOSS1")
        self.client.post(reverse("register"), signup())                       # the form carries no code at all
        client = Client.objects.get(user__email="new@x.io")
        self.assertEqual(client.referred_by, self.ib)
        self.assertNotIn("ref", self.client.session)                          # used up

    def test_the_partner_is_remembered_if_the_visitor_browses_away_first(self):
        self.client.get(reverse("register") + "?ref=BOSS1")
        self.client.get(reverse("login"))                                      # looks at another page
        self.client.get(reverse("register"))                                   # comes back without the code in the address
        self.client.post(reverse("register"), signup("later@x.io"))
        self.assertEqual(Client.objects.get(user__email="later@x.io").referred_by, self.ib)

    def test_a_form_error_keeps_the_partner(self):
        self.client.get(reverse("register") + "?ref=BOSS1")
        bad = signup("err@x.io", password2="different")
        r = self.client.post(reverse("register"), bad)
        self.assertContains(r, "You are joining through your partner")
        self.client.post(reverse("register"), signup("err@x.io"))
        self.assertEqual(Client.objects.get(user__email="err@x.io").referred_by, self.ib)

    def test_a_link_of_a_partner_who_is_not_active_still_lets_the_person_register(self):
        IBProfile.objects.filter(pk=self.ib.pk).update(status="suspended")
        r = self.client.get(reverse("referral_link", args=["BOSS1"]), follow=True)
        self.assertContains(r, "This partner link is not active")
        self.client.post(reverse("register"), signup("free@x.io"))
        self.assertIsNone(Client.objects.get(user__email="free@x.io").referred_by)

    def test_a_wrong_code_is_harmless(self):
        r = self.client.get(reverse("referral_link", args=["NOSUCH"]), follow=True)
        self.assertContains(r, "This partner link is not active")
        self.client.post(reverse("register"), signup("wrong@x.io"))
        self.assertIsNone(Client.objects.get(user__email="wrong@x.io").referred_by)

    def test_the_old_links_and_posts_still_work(self):
        self.client.get(reverse("register") + "?ref=boss1")                    # a link shared before: /register/?ref=CODE
        self.client.post(reverse("register"), signup("old@x.io", ref="BOSS1"))
        self.assertEqual(Client.objects.get(user__email="old@x.io").referred_by, self.ib)
