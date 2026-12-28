"""Health address, request timing, JSON logs, the speed card, the update script, and the small page-feel touches."""

import json
import logging
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from clients.tests import make_owner
from core import speed
from core.jsonlog import JsonFormatter

ROOT = Path(settings.BASE_DIR)


class HealthTests(TestCase):
    def test_the_health_address_answers_ok_without_signing_in_and_is_never_kept(self):
        r = self.client.get(reverse("healthz"))
        self.assertEqual((r.status_code, r.json()), (200, {"ok": True}))
        self.assertIn("no-cache", r["Cache-Control"])
        self.assertEqual(self.client.get("/healthz/").status_code, 200)

    def test_it_says_503_when_the_database_cannot_be_read(self):
        with mock.patch("core.health.Setting.objects") as objects:
            objects.exists.side_effect = RuntimeError("database down")
            r = self.client.get(reverse("healthz"))
        self.assertEqual((r.status_code, r.json()), (503, {"ok": False}))

    def test_only_get_is_answered(self):
        self.assertEqual(self.client.post(reverse("healthz")).status_code, 405)


class SpeedTests(TestCase):
    def setUp(self):
        speed.reset()
        self.addCleanup(speed.reset)

    def test_percentiles_use_the_nearest_rank(self):
        values = list(range(1, 101))
        self.assertEqual((speed.percentile(values, 50), speed.percentile(values, 95), speed.percentile(values, 99)), (50.0, 95.0, 99.0))
        self.assertEqual(speed.percentile([7], 95), 7.0)
        self.assertEqual(speed.percentile([], 95), 0.0)

    def test_every_page_is_timed_by_route_name_and_static_files_are_not(self):
        for _ in range(3):
            self.client.get(reverse("login"))
        self.client.get("/static/css/app.css")
        s = speed.summary(at_least=1)
        self.assertEqual(s["count"], 3)
        self.assertEqual([w["route"] for w in s["worst"]], ["login"])
        self.assertGreaterEqual(s["p95"], s["p50"])
        self.client.get("/no/such/page/")
        self.assertIn("unmatched", [w["route"] for w in speed.summary(at_least=1)["worst"]])

    def test_a_slow_page_is_counted_and_logged_as_a_warning_and_a_server_error_is_counted(self):
        speed.record("report", "GET", 200, 3500.0)
        speed.record("report", "GET", 500, 40.0)
        s = speed.summary(at_least=1)
        self.assertEqual((s["slow"], s["errors"]), (1, 1))
        with self.assertLogs("crm.request", level="INFO") as logs:
            speed.record("report", "GET", 200, 3500.0)
            speed.record("report", "GET", 200, 12.0)
        self.assertEqual([r.levelname for r in logs.records], ["WARNING", "INFO"])

    def test_a_request_line_has_only_the_route_method_status_and_time(self):
        with self.assertLogs("crm.request", level="INFO") as logs:
            self.client.get(reverse("login") + "?next=/secret/&email=a@b.io")
        line = json.loads(JsonFormatter().format(logs.records[0]))
        self.assertEqual(set(line), {"time", "level", "logger", "message", "route", "method", "status", "ms"})
        self.assertEqual((line["route"], line["method"], line["status"]), ("login", "GET", 200))
        self.assertNotIn("secret", json.dumps(line))
        self.assertNotIn("a@b.io", json.dumps(line))

    def test_the_owner_sees_the_speed_card_on_the_database_admin_start_page(self):
        owner = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True, is_superuser=True))
        self.client.force_login(owner)
        self.client.get(reverse("login"))
        r = self.client.get("/admin/")
        self.assertContains(r, 'id="speed-card"')
        self.assertContains(r, "Slowest 5 in 100 (p95)")


class JsonLogTests(SimpleTestCase):
    def test_a_line_is_json_with_the_extra_fields_and_a_traceback(self):
        log = logging.getLogger("crm.test_json")
        try:
            raise ValueError("boom")
        except ValueError:
            record = log.makeRecord("crm.test_json", logging.ERROR, __file__, 1, "went wrong: %s", ("here",), __import__("sys").exc_info(), extra={"login": 123})
        line = json.loads(JsonFormatter().format(record))
        self.assertEqual((line["level"], line["message"], line["login"]), ("ERROR", "went wrong: here", 123))
        self.assertIn("ValueError: boom", line["exc"])
        self.assertTrue(line["time"].endswith("+00:00"))
        noisy = log.makeRecord("django.request", logging.ERROR, __file__, 1, "Server Error: /x/", (), None, extra={"request": "<WSGIRequest: GET '/x/?email=a@b.io'>", "status_code": 500})
        self.assertNotIn("a@b.io", JsonFormatter().format(noisy))

    def test_the_settings_send_problems_to_the_console_and_requests_to_their_own_log(self):
        self.assertEqual(settings.LOGGING["root"]["handlers"], ["json_console"])
        self.assertIn("crm.request", settings.LOGGING["loggers"])
        self.assertFalse(settings.LOGGING["loggers"]["crm.request"]["propagate"])
        self.assertEqual(settings.MIDDLEWARE[0], "core.middleware.RequestTimingMiddleware")


class UpdateScriptTests(SimpleTestCase):
    def setUp(self):
        self.raw = (ROOT / "deploy/update.ps1").read_bytes()
        self.text = self.raw.decode("ascii")                         # plain ASCII: Windows PowerShell 5.1 reads it in the old code page

    def test_it_rolls_back_never_migrates_and_never_prints_the_env_file(self):
        for needle in ("reset --hard", "migrations", "ff-only", "Get-SiteName", "nssm restart", "collectstatic", "porcelain"):
            self.assertIn(needle, self.text)
        self.assertNotIn("manage.py\") migrate", self.text)
        self.assertNotRegex(self.text, r"(?i)write-host[^\n]*\.env|cat[^\n]*\.env")

    def test_it_asks_for_the_address_the_crm_answers_to_not_a_bare_ip(self):
        self.assertIn("$req.Host = $siteName", self.text)
        self.assertIn("CRM_ALLOWED_HOSTS", self.text)


class PageFeelTests(SimpleTestCase):
    def test_page_transitions_respect_reduced_motion(self):
        base = (ROOT / "templates/base.html").read_text(encoding="utf-8")
        self.assertIn("@view-transition{navigation:auto}", base)
        self.assertIn("prefers-reduced-motion: reduce", base[:base.index("</head>")])
        self.assertLess(base.index("@view-transition"), base.index("</head>"))

    def test_buttons_are_switched_off_for_a_moment_after_a_post_so_a_double_click_sends_once(self):
        base = (ROOT / "templates/base.html").read_text(encoding="utf-8")
        for needle in ("addEventListener('submit'", "e.defaultPrevented", "setTimeout(function () {", "'pageshow'", "data-no-guard", "e.submitter.name", "data-sent-copy"):
            self.assertIn(needle, base)

    def test_skeleton_bars_and_a_stable_scrollbar_are_in_the_stylesheet(self):
        css = (ROOT / "static/css/app.css").read_text(encoding="utf-8")
        for needle in (".skeleton", "skeleton-shimmer", "scrollbar-gutter: stable"):
            self.assertIn(needle, css)
        self.assertIn('class="skeleton"', (ROOT / "templates/staff/mt5_users.html").read_text(encoding="utf-8"))
        self.assertIn('class="skeleton"', (ROOT / "templates/portal/live_pnl.html").read_text(encoding="utf-8"))

    def test_the_logo_has_its_size_so_the_page_does_not_jump_when_it_loads(self):
        for name in ("base.html", "desk/base.html", "clients/register.html", "registration/login.html"):
            text = (ROOT / "templates" / name).read_text(encoding="utf-8")
            tags = re.findall(r'<img class="[a-z-]+" src="\{% static \'img/stg-logo\.png\' %\}[^>]*>', text)
            self.assertTrue(tags, name)
            for tag in tags:
                self.assertIn('width="1406" height="595"', tag, name)


class StudioRemovedTests(SimpleTestCase):
    def test_no_page_shell_loads_or_switches_on_the_studio_look_and_its_files_are_gone(self):
        for name in ("base.html", "desk/base.html"):
            text = (ROOT / "templates" / name).read_text(encoding="utf-8")
            for needle in ("studio.css", "studio.js", "studioFx", "classList.add('studio')"):
                self.assertNotIn(needle, text, name)
        self.assertFalse((ROOT / "static/css/studio.css").exists())
        self.assertFalse((ROOT / "static/js/studio.js").exists())
