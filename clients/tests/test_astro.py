"""The Astro box and page (TRD Astro): what is sent, what is kept, and that the key never leaks. The API is faked; nothing leaves the computer."""

import io
import json
import urllib.error
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from clients import astro
from clients.models import AstroProfile, AuditLog, Client

KEY = "tk_fake_key_for_tests_only_0123456789"
FORM = {"birth_date": "1985-08-15", "time_quality": "exact", "birth_time": "14:30", "place_name": "Chennai, IN", "place_lat": "13.088", "place_lon": "80.278",
        "place_tz": "Asia/Kolkata", "place_country": "IN", "name_system": "chaldean", "gender": "", "agree": "on"}


class Fake:
    """Stands in for astro.call: remembers each request, answers like TRD Astro."""

    def __init__(self):
        self.calls, self.forget_users = [], False

    def __call__(self, method, path, body=None, params=None, timeout=20):
        self.calls.append((method, path, body))
        if path == "/terms-version":
            return {"version": "terms-2026-11-a", "terms_url": "https://trdastro.com/terms", "privacy_url": "https://trdastro.com/privacy"}
        if path == "/users" and method == "POST":
            return {"user_id": "u_abc123"}
        if path.endswith("/embed-link"):
            if self.forget_users:
                self.forget_users = False
                raise astro.AstroError(404, "not_found", "Unknown user.")
            return {"url": "https://trdastro.com/embed?t=once", "expires_in": 300, "single_use": True}
        return {}


class Base(TestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch.dict("os.environ", {"TRD_ASTRO_KEY": KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fake = Fake()
        p = mock.patch.object(astro, "call", self.fake)
        p.start()
        self.addCleanup(p.stop)
        u = get_user_model().objects.create_user("asha", password="p" * 12, email="asha@x.io", first_name="Asha", last_name="Rao")
        self.c = Client.objects.create(user=u, country="India", kyc_status="approved")
        self.client.force_login(u)


class Box(Base):
    def test_the_box_is_on_the_home_page_only_when_a_key_is_set(self):
        r = self.client.get(reverse("client_home"))
        self.assertContains(r, 'class="astro-card"')
        self.assertContains(r, "Your chart, market outlook and trade review.")
        with mock.patch.dict("os.environ", {"TRD_ASTRO_KEY": ""}):
            self.assertNotContains(self.client.get(reverse("client_home")), "astro-card")
            self.assertContains(self.client.get(reverse("client_astro")), "not switched on yet")


class SavingTheDetails(Base):
    def test_the_form_asks_for_consent_and_shows_the_terms_links(self):
        r = self.client.get(reverse("client_astro"))
        self.assertContains(r, 'id="astro-form"')
        self.assertContains(r, "https://trdastro.com/terms")
        self.assertContains(r, "https://trdastro.com/privacy")

    def test_the_form_starts_from_what_the_account_already_knows(self):
        import datetime
        Client.objects.filter(pk=self.c.pk).update(date_of_birth=datetime.date(2003, 8, 4))
        r = self.client.get(reverse("client_astro"))
        self.assertContains(r, "Asha Rao")                                  # the name is never typed again
        self.assertContains(r, 'type="hidden" name="birth_date" value="2003-08-04"')    # the date of birth is not asked again
        self.assertNotContains(r, 'type="date" name="birth_date"')
        self.assertContains(r, "the time and place of birth")               # and only these two are asked
        self.assertContains(r, 'data-cc="IN"')                              # the city search starts with the client's own country

    def test_a_client_without_a_date_of_birth_on_file_is_asked_for_it(self):
        r = self.client.get(reverse("client_astro"))
        self.assertContains(r, 'type="date" name="birth_date"')

    def test_a_saved_form_creates_the_user_with_consent_and_accepts_the_terms(self):
        r = self.client.post(reverse("client_astro_save"), FORM)
        self.assertRedirects(r, reverse("client_astro"), fetch_redirect_response=False)
        p = AstroProfile.objects.get(client=self.c)
        self.assertEqual((p.remote_user_id, p.remote_mode, p.terms_version), ("u_abc123", "test", "terms-2026-11-a"))
        sent = {(m, path): b for m, path, b in self.fake.calls}
        user = sent[("POST", "/users")]
        self.assertEqual(user["external_ref"], f"crm-{self.c.pk}")
        self.assertEqual(user["consent"], {"store_profile": True, "store_trade_imports": False})
        self.assertEqual(user["profile"]["birth"], {"local": "1985-08-15T14:30", "tz": "Asia/Kolkata", "lat": 13.088, "lon": 80.278, "quality": "exact"})
        self.assertEqual(user["profile"]["name"], "Asha Rao")
        self.assertEqual(sent[("POST", "/users/u_abc123/terms-acceptance")], {"version": "terms-2026-11-a"})
        flat = json.dumps(user).lower()
        for word in ("password", "asha@x.io", "login", "mt5"):
            self.assertNotIn(word, flat)
        self.assertTrue(AuditLog.objects.filter(action="astro_profile_saved", client=self.c).exists())
        self.assertContains(self.client.get(reverse("client_astro")), 'id="astro-frame"')

    def test_nothing_is_sent_without_the_tick_or_with_a_wrong_time_zone_or_place(self):
        for change in ({"agree": ""}, {"place_tz": "Mars/Base"}, {"place_lat": "", "place_lon": ""}, {"birth_date": "2999-01-01"}, {"birth_time": "", "time_quality": "exact"}):
            self.client.post(reverse("client_astro_save"), {**FORM, **change})
        self.assertFalse(AstroProfile.objects.exists())
        self.assertEqual([c for c in self.fake.calls if c[1] == "/users"], [])

    def test_an_unknown_birth_time_is_allowed_and_sent_as_such(self):
        self.client.post(reverse("client_astro_save"), {**FORM, "time_quality": "unknown", "birth_time": ""})
        user = [b for m, path, b in self.fake.calls if path == "/users"][0]
        self.assertEqual((user["profile"]["birth"]["local"], user["profile"]["birth"]["quality"]), ("1985-08-15T12:00", "unknown"))

    def test_a_refusal_by_trd_astro_is_shown_and_nothing_is_kept(self):
        def refuse(method, path, body=None, params=None, timeout=20):
            if path == "/users":
                raise astro.AstroError(422, "validation_failed", "Fix the birth place.")
            return {"version": "v1"}
        with mock.patch.object(astro, "call", refuse):
            r = self.client.post(reverse("client_astro_save"), FORM, follow=True)
        self.assertContains(r, "Fix the birth place.")
        self.assertFalse(AstroProfile.objects.exists())


class TheLink(Base):
    def setUp(self):
        super().setUp()
        self.client.post(reverse("client_astro_save"), FORM)
        self.fake.calls.clear()

    def test_every_open_asks_for_a_fresh_single_use_link(self):
        r = self.client.post(reverse("client_astro_link"))
        self.assertEqual(r.json(), {"url": "https://trdastro.com/embed?t=once"})
        self.assertEqual(self.fake.calls, [("POST", "/users/u_abc123/embed-link", {"ttl_seconds": 300})])
        self.assertEqual(self.client.get(reverse("client_astro_link")).status_code, 405)

    def test_a_user_the_sandbox_has_forgotten_is_made_again_and_the_link_is_asked_for_once_more(self):
        self.fake.forget_users = True
        r = self.client.post(reverse("client_astro_link"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual([path for _m, path, _b in self.fake.calls], ["/users/u_abc123/embed-link", "/users", "/users/u_abc123/terms-acceptance", "/users/u_abc123/embed-link"])

    def test_the_page_shows_the_test_mode_note_and_never_the_key(self):
        html = self.client.get(reverse("client_astro")).content.decode()
        self.assertIn("Test mode", html)
        self.assertNotIn(KEY, html)
        self.assertNotIn(KEY, self.client.post(reverse("client_astro_link")).content.decode())

    def test_a_failure_is_told_plainly(self):
        with mock.patch.object(astro, "call", side_effect=astro.AstroError(0, "unreachable", "TRD Astro could not be reached.")):
            r = self.client.post(reverse("client_astro_link"))
        self.assertEqual((r.status_code, r.json()), (502, {"error": "TRD Astro could not be reached."}))

    def test_deleting_removes_the_user_there_and_here(self):
        self.client.post(reverse("client_astro_delete"))
        self.assertFalse(AstroProfile.objects.exists())
        self.assertIn(("DELETE", "/users/u_abc123", None), self.fake.calls)

    def test_nothing_is_deleted_here_when_trd_astro_cannot_delete(self):
        with mock.patch.object(astro, "call", side_effect=astro.AstroError(500, "internal_error", "Try later.")):
            self.client.post(reverse("client_astro_delete"))
        self.assertTrue(AstroProfile.objects.exists())


class TheApiClient(TestCase):
    def setUp(self):
        patcher = mock.patch.dict("os.environ", {"TRD_ASTRO_KEY": KEY})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_key_goes_in_a_header_and_never_into_an_error(self):
        seen = {}

        def refuse(request, timeout=0):
            seen["key"], seen["url"] = request.get_header("X-api-key"), request.full_url
            raise urllib.error.HTTPError(request.full_url, 403, "no", {}, io.BytesIO(b'{"error":"ip_not_allowed","message":"Not from this address.","your_ip":"203.0.113.7"}'))
        with mock.patch("urllib.request.urlopen", refuse):
            with self.assertRaises(astro.AstroError) as caught:
                astro.call("GET", "/terms-version")
        self.assertEqual(seen["key"], KEY)
        self.assertNotIn(KEY, seen["url"])
        self.assertEqual((caught.exception.status, caught.exception.code, caught.exception.data["your_ip"]), (403, "ip_not_allowed", "203.0.113.7"))
        self.assertNotIn(KEY, str(caught.exception))

    def test_no_answer_is_an_error_without_details(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("boom " + KEY)):
            with self.assertRaises(astro.AstroError) as caught:
                astro.call("GET", "/terms-version")
        self.assertNotIn(KEY, str(caught.exception))
        self.assertEqual(caught.exception.status, 0)

    def test_the_check_command_never_prints_the_key_and_tells_which_address_to_list(self):
        out = io.StringIO()
        with mock.patch.object(astro, "call", side_effect=astro.AstroError(403, "ip_not_allowed", "Not from this address.", {"your_ip": "203.0.113.7"})):
            call_command("astro_check", stdout=out)
        text = out.getvalue()
        self.assertNotIn(KEY, text)
        self.assertIn("203.0.113.7", text)
        self.assertIn("Key kind: test", text)
