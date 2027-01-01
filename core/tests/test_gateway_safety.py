"""The pause switch on outside services, the RameePay test button, and the optional Redis and tracing switches."""

import io
import urllib.error
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients import rameepay, sumsub, xlink
from clients.tests import make_owner
from core import breaker, tracing
from core.breaker import Breaker


class _Ctx:
    def __init__(self, inner):
        self.inner = inner

    def __enter__(self):
        return self.inner

    def __exit__(self, *a):
        return False


class FakeClock:
    now = 1000.0

    def __call__(self):
        return self.now


@override_settings(CRM_BREAKERS_ON=True)
class BreakerTests(SimpleTestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.b = Breaker("Test service", failures=3, cool_seconds=60, clock=self.clock)
        self.addCleanup(lambda: breaker._all.remove(self.b))

    def test_it_pauses_after_repeated_failures_then_lets_one_call_through(self):
        for _ in range(3):
            self.b.check(RuntimeError, "Test service")
            self.b.bad()
        with self.assertRaisesRegex(RuntimeError, "not answering"):
            self.b.check(RuntimeError, "Test service")
        self.clock.now += 61
        self.b.check(RuntimeError, "Test service")            # the one call after the pause
        self.b.bad()                                          # it failed: paused again at once
        with self.assertRaises(RuntimeError):
            self.b.check(RuntimeError, "Test service")
        self.clock.now += 61
        self.b.check(RuntimeError, "Test service")
        self.b.good()                                         # it worked: closed for good
        self.b.bad(); self.b.bad()
        self.b.check(RuntimeError, "Test service")

    def test_a_success_in_between_starts_the_count_again(self):
        self.b.bad(); self.b.bad(); self.b.good(); self.b.bad(); self.b.bad()
        self.b.check(RuntimeError, "Test service")

    @override_settings(CRM_BREAKERS_ON=False)
    def test_it_can_be_switched_off(self):
        for _ in range(10):
            self.b.bad()
        self.b.check(RuntimeError, "Test service")

    def test_the_snapshot_lists_open_ones(self):
        for _ in range(3):
            self.b.bad()
        self.assertIn({"name": "Test service", "open": True}, breaker.snapshot())


@override_settings(CRM_BREAKERS_ON=True)
class ServicesUseTheSwitchTests(SimpleTestCase):
    def setUp(self):
        breaker.reset_all()
        self.addCleanup(breaker.reset_all)

    def down(self, *a, **k):
        raise urllib.error.URLError("no route")

    def test_rameepay_stops_calling_after_five_unreachable_answers(self):
        with mock.patch("urllib.request.urlopen", side_effect=self.down) as opened:
            for _ in range(5):
                with self.assertRaisesRegex(rameepay.RameePayError, "could not be reached"):
                    rameepay._post_json("https://x/y", {})
            with self.assertRaisesRegex(rameepay.RameePayError, "not answering"):
                rameepay._post_json("https://x/y", {})
        self.assertEqual(opened.call_count, 5)                # the sixth did not even try

    def test_rameepay_calls_carry_our_own_name_not_pythons(self):
        seen = {}

        def fake(request, timeout=0):
            seen.update({k.lower(): v for k, v in request.header_items()})
            return io.BytesIO(b'{"success": false, "message": "x"}')
        with mock.patch("urllib.request.urlopen", side_effect=lambda r, timeout=0: _Ctx(fake(r))):
            rameepay._post_json("https://x/y", {})
        self.assertEqual(seen["user-agent"], "stg-crm")                      # Cloudflare refuses the default Python-urllib name with 403

    def test_a_blocked_403_says_whose_firewall(self):
        def blocked(*a, **k):
            raise urllib.error.HTTPError("https://x", 403, "no", {}, io.BytesIO(b"error code: 1010"))
        with mock.patch("urllib.request.urlopen", side_effect=blocked):
            with self.assertRaisesRegex(rameepay.RameePayError, "HTTP 403.*ask RameePay"):
                rameepay._post_json("https://x/y", {})

    def test_a_refusal_is_an_answer_not_a_failure(self):
        def refuse(*a, **k):
            raise urllib.error.HTTPError("https://x", 400, "bad", {}, io.BytesIO(b'{"message": "bad amount"}'))
        with mock.patch("urllib.request.urlopen", side_effect=refuse):
            for _ in range(8):
                self.assertEqual(rameepay._post_json("https://x/y", {}), {"message": "bad amount"})
        self.assertFalse(rameepay.BREAKER.is_open())

    def test_server_errors_count_and_xlink_and_sumsub_have_their_own_switch(self):
        with mock.patch("urllib.request.urlopen", side_effect=self.down):
            for _ in range(5):
                with self.assertRaises(xlink.XLinkError):
                    xlink._post_json("https://x/y", "k", {})
                with self.assertRaises(sumsub.SumsubError):
                    sumsub._send("GET", "/x", b"", {})
        self.assertTrue(xlink.BREAKER.is_open() and sumsub.BREAKER.is_open())
        self.assertFalse(rameepay.BREAKER.is_open())          # one service being down does not pause the others
        with self.assertRaisesRegex(sumsub.SumsubError, "not answering"):
            sumsub._send("GET", "/x", b"", {})


class RameePayTestButtonTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True, is_superuser=True))
        self.client.force_login(self.owner)

    def press(self):
        return self.client.post(reverse("gateway_check_rameepay"), follow=True)

    def test_good_answer_says_so_and_shows_no_balance(self):
        with mock.patch("clients.rameepay.balance", return_value={"payout_balance": 123456.78}):
            r = self.press()
        self.assertContains(r, "RameePay answered")
        self.assertNotContains(r, "123456")

    def test_each_kind_of_failure_gets_a_plain_hint(self):
        for text, hint in (("RameePay could not be reached. Nothing was changed; try again.", "cannot reach RameePay"),
                           ("RameePay is not set up: put the agent code, the Encryption Key and the Signing Key (64 characters each) in .env.", "RAMEEPAY_SIGNING_KEY"),
                           ("The answer from RameePay could not be read. Check the Encryption Key.", "Copy it again"),
                           ("RameePay did not accept the agent code, keys or signature. Copy them again.", "Regenerating keys there replaces both"),
                           ("RameePay says the clock is out of sync (more than 5 minutes).", "date and time to automatic"),
                           ("IP not allowed", "ask RameePay support")):
            with mock.patch("clients.rameepay.balance", side_effect=rameepay.RameePayError(text)):
                r = self.press()
            self.assertContains(r, text)
            self.assertContains(r, hint)

    def test_only_the_owner_and_only_by_post(self):
        self.assertEqual(self.client.get(reverse("gateway_check_rameepay")).status_code, 405)
        self.client.logout()
        user = get_user_model().objects.create_user("helper", password="h" * 12, is_staff=True)
        self.client.force_login(user)
        with mock.patch("clients.rameepay.balance") as asked:
            self.client.post(reverse("gateway_check_rameepay"))
        asked.assert_not_called()

    def test_the_button_is_on_the_gateways_page_for_rameepay_only(self):
        r = self.client.get(reverse("gateways"))
        self.assertEqual(r.content.decode().count("Test the connection"), 1)


class OptionalSwitchesTests(SimpleTestCase):
    def test_tracing_is_off_without_an_address_and_never_breaks_when_the_packages_are_missing(self):
        with mock.patch.dict("os.environ", {"OTEL_EXPORTER_OTLP_ENDPOINT": ""}):
            self.assertFalse(tracing.setup())
        with mock.patch.dict("os.environ", {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318"}):
            self.assertFalse(tracing.setup())                 # the opentelemetry packages are not installed here: it says no, it does not crash

    def test_redis_is_not_used_unless_asked_and_installed(self):
        from django.conf import settings
        self.assertFalse(settings.CRM_REDIS_ACTIVE)
        self.assertIn("LocMemCache", settings.CACHES["default"]["BACKEND"])

    def test_the_check_warns_when_an_address_is_set_but_the_package_is_missing(self):
        from core.checks import redis_check
        with override_settings(CRM_REDIS_URL="redis://127.0.0.1:6379/1", CRM_REDIS_ACTIVE=False):
            self.assertEqual([w.id for w in redis_check(None)], ["core.W002"])
        with override_settings(CRM_REDIS_URL="", CRM_REDIS_ACTIVE=False):
            self.assertEqual(redis_check(None), [])

    def test_the_scaling_notes_exist_and_name_the_real_blockers(self):
        from pathlib import Path
        from django.conf import settings
        text = (Path(settings.BASE_DIR) / "docs/SCALING.md").read_text(encoding="utf-8")
        for needle in ("lock files", "healthz", "CRM_REDIS_URL", "health_uri"):
            self.assertIn(needle, text)
