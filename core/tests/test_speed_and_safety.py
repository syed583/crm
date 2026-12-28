"""Speed and safety basics: settings read once per page, lazy pictures, debounced filters, Argon2id, cookie flags, no hand-written SQL."""

import importlib.util
import re
import unittest
from collections import Counter
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from clients.models import Client
from core.models import Setting, _begin_request, _end_request

ROOT = Path(settings.BASE_DIR)


def _setting_reads(queries):
    return [q["sql"] for q in queries if '"core_setting"' in q["sql"]]


class SettingReadsTests(TestCase):
    def tearDown(self):
        _end_request()

    def test_inside_a_request_each_setting_is_read_from_the_database_once(self):
        Setting.set("company_name", "TEST Company")
        _begin_request()
        with CaptureQueriesContext(connection) as q:
            values = {Setting.get("company_name") for _ in range(8)}
        self.assertEqual(values, {"TEST Company"})
        self.assertEqual(len(_setting_reads(q.captured_queries)), 1)

    def test_a_default_is_remembered_too_and_a_blank_value_still_gives_the_default(self):
        _begin_request()
        with CaptureQueriesContext(connection) as q:
            self.assertEqual(Setting.get("usd_inr_rate"), "100")
            self.assertEqual(Setting.get("usd_inr_rate"), "100")
        self.assertEqual(len(_setting_reads(q.captured_queries)), 1)
        Setting.set("usd_inr_rate", "")
        self.assertEqual(Setting.get("usd_inr_rate"), "100")

    def test_a_change_is_seen_at_once_even_inside_the_same_request(self):
        _begin_request()
        Setting.set("company_name", "First")
        self.assertEqual(Setting.get("company_name"), "First")
        Setting.set("company_name", "Second")
        self.assertEqual(Setting.get("company_name"), "Second")
        Setting.objects.get(key="company_name").save()          # saved from the admin: also forgets
        Setting.objects.filter(key="company_name").first().delete()
        self.assertEqual(Setting.get("company_name"), Setting.DEFAULTS["company_name"])

    def test_nothing_is_kept_when_no_request_is_running(self):
        Setting.set("company_name", "Before")
        self.assertEqual(Setting.get("company_name"), "Before")
        Setting.objects.filter(key="company_name").update(value="After")      # a write that sends no signal
        self.assertEqual(Setting.get("company_name"), "After")

    def test_a_request_does_not_leak_into_the_next_one(self):
        Setting.set("company_name", "One")
        self.client.get(reverse("login"))
        Setting.objects.filter(key="company_name").update(value="Two")
        with CaptureQueriesContext(connection) as q:
            r = self.client.get(reverse("login"))
        self.assertContains(r, "Two")
        self.assertNotIn("One", r.content.decode())

    def test_a_signed_in_page_never_reads_the_same_setting_twice(self):
        user = get_user_model().objects.create_user("alice", password="p" * 12, first_name="Alice", email="a@x.io")
        Client.objects.create(user=user, country="AE", kyc_status=Client.KYC.APPROVED)
        self.client.force_login(user)
        with CaptureQueriesContext(connection) as q:
            r = self.client.get(reverse("client_money"))
        self.assertEqual(r.status_code, 200)
        repeated = {sql[:90]: n for sql, n in Counter(_setting_reads(q.captured_queries)).items() if n > 1}
        self.assertEqual(repeated, {})


class PicturesAndFiltersTests(TestCase):
    def test_every_picture_but_the_logo_loads_lazily(self):
        problems = []
        for path in (ROOT / "templates").rglob("*.html"):
            for tag in re.findall(r"<img\b[^>]*>", path.read_text(encoding="utf-8")):
                if "logo" in tag:
                    continue                                   # the logo is on the first screen: it must not wait
                if 'loading="lazy"' not in tag:
                    problems.append(f"{path.relative_to(ROOT)}: {tag[:80]}")
        self.assertEqual(problems, [])

    def test_the_type_to_filter_boxes_wait_for_a_pause_in_typing(self):
        base = (ROOT / "templates/base.html").read_text(encoding="utf-8")
        self.assertIn("window.debounce=", base)
        self.assertLess(base.index("window.debounce="), base.index("</head>"))      # defined before any page script uses it
        for name in ("core/countries.html", "ib/symbol_groups.html", "ib/_add_rule_group.html", "ib/staff_list.html",
                     "portal/trade_costs.html", "portal/auto_accounts.html"):
            text = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertIn("addEventListener('input', debounce(", text, name)
        self.assertIn("filterSymbols = debounce(", base)


class LogoTests(TestCase):
    def test_the_logo_comes_as_a_small_webp_with_the_png_as_the_fallback(self):
        webp = ROOT / "static/img/stg-logo-small.webp"
        self.assertTrue(webp.exists())
        self.assertLess(webp.stat().st_size, 60_000)                      # the png is 260 KB
        for name in ("base.html", "desk/base.html", "clients/register.html", "registration/login.html"):
            text = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertEqual(text.count("stg-logo-small.webp"), text.count("img/stg-logo.png"), name)
            self.assertIn('<picture><source type="image/webp"', text, name)
        r = self.client.get(reverse("login"))
        self.assertContains(r, "stg-logo-small.webp")
        self.assertContains(r, "stg-logo.png")


class PasswordAndCookieTests(TestCase):
    def test_cookie_flags_are_spelled_out(self):
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertTrue(settings.CSRF_COOKIE_HTTPONLY)
        self.assertEqual(settings.SESSION_COOKIE_SAMESITE, "Lax")
        self.assertEqual(settings.CSRF_COOKIE_SAMESITE, "Lax")
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)

    def test_argon2_is_first_exactly_when_the_package_is_installed(self):
        installed = importlib.util.find_spec("argon2") is not None
        first = settings.PASSWORD_HASHERS[0]
        self.assertEqual(first.endswith("Argon2PasswordHasher"), installed)
        self.assertTrue(any(h.endswith("PBKDF2PasswordHasher") for h in settings.PASSWORD_HASHERS))     # old passwords still verify

    @unittest.skipUnless(importlib.util.find_spec("argon2"), "argon2-cffi is not installed on this computer")
    def test_new_passwords_are_argon2id_and_old_ones_are_upgraded_when_the_person_signs_in(self):
        self.assertTrue(make_password("a-long-test-password").startswith("argon2$argon2id$"))
        user = get_user_model().objects.create_user("bob", password="x")
        old = make_password("a-long-test-password", hasher="pbkdf2_sha256")
        get_user_model().objects.filter(pk=user.pk).update(password=old)
        self.assertTrue(self.client.login(username="bob", password="a-long-test-password"))
        user.refresh_from_db()
        self.assertTrue(user.password.startswith("argon2$argon2id$"))
        self.assertTrue(check_password("a-long-test-password", user.password))
        self.assertFalse(check_password("another-password", user.password))


class NoHandWrittenSqlTests(TestCase):
    """Every query goes through Django's ORM, which sends the values separately from the SQL, so nothing typed by a person can change a query.
    If this fails, a hand-written query was added: check that no value is put into the text of the SQL, then add it to ALLOWED."""

    ALLOWED = {"ib/rules.py"}      # reads the column names of one table; takes no input from anyone
    PATTERN = re.compile(r"\.raw\(|\.extra\(|RawSQL\(|connection\.cursor\(|connections\[[^\]]+\]\.cursor\(|\.execute\(")

    def test_no_raw_sql_outside_the_reviewed_places(self):
        found = []
        for path in ROOT.rglob("*.py"):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith((".venv/", "venv/", "staticfiles/")) or "/migrations/" in rel or "/tests/" in rel or rel.endswith("/tests.py") or rel in self.ALLOWED:
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if self.PATTERN.search(line) and not line.lstrip().startswith("#"):
                    found.append(f"{rel}:{n}: {line.strip()[:80]}")
        self.assertEqual(found, [])


class CompressionTests(TestCase):
    def test_the_caddy_files_compress_with_zstd_and_gzip(self):
        for name in ("Caddyfile.example", "Caddyfile.stox50"):
            self.assertIn("encode zstd gzip", (ROOT / "deploy" / name).read_text(encoding="utf-8"), name)
