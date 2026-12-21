"""TRDGO inside the client area: a one-time sign-in link made by the CRM for the logged-in client, the key never leaving the server."""

import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import trdgo
from clients.models import AuditLog, Client

KEY = "test-partner-key-not-real"
LINK = "https://trdgo.ai/sso/once-only-link"


class FakeAnswer:
    def __init__(self, status=200, body=None):
        self.status, self._raw = status, json.dumps(body if body is not None else {"url": LINK}).encode()

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@override_settings(CRM_REQUIRE_2FA=False)
class TrdgoTests(TestCase):
    def setUp(self):
        p = mock.patch.dict("os.environ", {"TRDGO_PARTNER_KEY": KEY})
        p.start()
        self.addCleanup(p.stop)
        u = get_user_model().objects.create_user("tg", password="p" * 12, email="tg@x.io", first_name="Tia", last_name="Go")
        self.c = Client.objects.create(user=u, country="United Arab Emirates", phone="+971 50 123 4567", kyc_status="approved")
        self.client.force_login(u)

    def test_the_link_is_asked_for_this_client_with_the_key_in_a_header_only(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeAnswer()) as op:
            r = self.client.get(reverse("client_trdgo_link"))
        self.assertEqual(r.json(), {"url": LINK})
        self.assertEqual(r["Cache-Control"], "no-store")
        req = op.call_args[0][0]
        self.assertEqual(req.get_header("Authorization"), "Bearer " + KEY)
        sent = json.loads(req.data)
        self.assertEqual(sent, {"email": "tg@x.io", "name": "Tia Go", "create": True, "phone": "+9715012 34567".replace(" ", "")})
        self.assertNotIn(KEY, req.data.decode())

    def test_without_a_phone_with_a_country_code_only_the_email_is_sent(self):
        for phone in ("", "0501234567", "12"):
            Client.objects.filter(pk=self.c.pk).update(phone=phone)
            self.c.refresh_from_db()
            self.assertNotIn("phone", trdgo.body_for(self.c), phone)
        Client.objects.filter(pk=self.c.pk).update(phone="00971501234567")
        self.c.refresh_from_db()
        self.assertEqual(trdgo.body_for(self.c)["phone"], "+971501234567")

    def test_a_refusal_is_told_plainly_and_shows_neither_key_nor_link(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeAnswer(500, {"error": "x"})):
            r = self.client.get(reverse("client_trdgo_link"))
        self.assertEqual(r.status_code, 502)
        self.assertNotIn(KEY, r.content.decode())
        self.assertIn("not available", r.json()["error"])

    def test_an_answer_that_is_not_an_https_link_is_refused(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeAnswer(200, {"url": "http://evil.example/x"})):
            self.assertEqual(self.client.get(reverse("client_trdgo_link")).status_code, 502)

    def test_the_link_is_never_written_to_the_audit_log_only_that_it_was_opened(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeAnswer()):
            self.client.get(reverse("client_trdgo_link"))
        entry = AuditLog.objects.filter(action="trdgo_opened").first()
        self.assertIsNotNone(entry)
        self.assertNotIn("once-only", f"{entry.detail}{entry.ip}")

    def test_it_is_off_without_a_key_and_the_menu_shows_it_only_when_on(self):
        self.assertContains(self.client.get(reverse("client_home")), reverse("client_trdgo"))
        with mock.patch.dict("os.environ", {"TRDGO_PARTNER_KEY": ""}):
            self.assertNotContains(self.client.get(reverse("client_home")), reverse("client_trdgo"))
            self.assertEqual(self.client.get(reverse("client_trdgo_link")).status_code, 404)
            self.assertContains(self.client.get(reverse("client_trdgo")), "not switched on")

    def test_staff_and_visitors_cannot_ask_for_a_link(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("client_trdgo_link")).status_code, 302)
        st = get_user_model().objects.create_user("st", password="p" * 12, is_staff=True)
        self.client.force_login(st)
        with mock.patch("urllib.request.urlopen") as op:
            self.assertNotEqual(self.client.get(reverse("client_trdgo_link")).status_code, 200)
        op.assert_not_called()

    def test_the_page_carries_the_new_tab_fallback(self):
        r = self.client.get(reverse("client_trdgo"))
        self.assertContains(r, 'id="trdgo"')
        self.assertContains(r, 'id="trdgo-tab"')
        self.assertContains(r, 'id="trdgo-full"')                       # the full screen button
        self.assertNotContains(r, KEY)
