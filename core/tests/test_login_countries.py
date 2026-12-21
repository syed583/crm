"""The login-country page: the figures per country, who may see it, and the world outline file the globe draws."""

import json
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from clients.models import AuditLog
from clients.tests import make_owner
from core import ipcountry, logincountries

CODES = {"1.0.0.1": "AU", "1.0.0.2": "AU", "2.0.0.1": "FR", "10.0.0.5": "LAN", "9.9.9.9": ""}


def fake_country(ip):
    return CODES.get(ip, "")


class Summary(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("agent", password="a" * 12, is_staff=True)
        for action, ip in [("client_login", "1.0.0.1"), ("client_login", "1.0.0.1"), ("client_login", "1.0.0.2"), ("staff_login", "1.0.0.1"), ("login_failed", "2.0.0.1"),
                           ("login_failed", "2.0.0.1"), ("client_login", "2.0.0.1"), ("client_login", "10.0.0.5"), ("client_login", "9.9.9.9"), ("password_reset", "1.0.0.1")]:
            AuditLog.objects.create(action=action, ip=ip, actor=self.user if action == "staff_login" else None)

    def test_one_row_per_country_busiest_first_and_the_rest_counted_apart(self):
        with mock.patch.object(ipcountry, "country_code", side_effect=fake_country):
            data = logincountries.summarise(30)
        rows = {r["code"]: r for r in data["rows"]}
        self.assertEqual([r["code"] for r in data["rows"]], ["AU", "FR"])
        self.assertEqual((rows["AU"]["logins"], rows["AU"]["staff"], rows["AU"]["clients"], rows["AU"]["failed"], rows["AU"]["ips"]), (4, 1, 3, 0, 2))
        self.assertEqual((rows["FR"]["logins"], rows["FR"]["failed"], rows["FR"]["ips"]), (1, 2, 1))
        self.assertEqual((data["totals"]["lan"], data["totals"]["unknown"], data["totals"]["countries"], data["totals"]["logins"], data["totals"]["failed"]), (1, 1, 2, 5, 2))

    def test_only_the_chosen_days_are_counted(self):
        AuditLog.objects.filter(ip="1.0.0.2").update(at=timezone.now() - timezone.timedelta(days=40))
        with mock.patch.object(ipcountry, "country_code", side_effect=fake_country):
            self.assertEqual({r["code"]: r["logins"] for r in logincountries.summarise(30)["rows"]}["AU"], 3)
            self.assertEqual({r["code"]: r["logins"] for r in logincountries.summarise(90)["rows"]}["AU"], 4)


class Page(TestCase):
    def test_the_owner_sees_the_globe_and_its_figures_and_a_support_agent_does_not(self):
        AuditLog.objects.create(action="client_login", ip="1.0.0.1")
        owner = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True))
        self.client.force_login(owner)
        with mock.patch.object(ipcountry, "country_code", side_effect=fake_country):
            html = self.client.get(reverse("login_countries"), {"days": "7"}).content.decode()
        self.assertIn('id="globe"', html)
        self.assertIn("data/world-110m.json", html)
        self.assertIn('data-code="AU"', html)
        self.assertIn("Australia", html)
        self.assertNotIn("1.0.0.1", html)            # an address is not shown here, only countries
        self.client.logout()
        self.client.force_login(get_user_model().objects.create_user("nobody", password="n" * 12, is_staff=True))
        self.assertNotEqual(self.client.get(reverse("login_countries")).status_code, 200)

    def test_a_wrong_period_falls_back_to_30_days(self):
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        self.assertEqual(self.client.get(reverse("login_countries"), {"days": "banana"}).context["period"], "30")


class WorldFile(TestCase):
    def test_every_country_of_the_crm_can_be_found_on_the_map(self):
        from core.countries import COUNTRIES
        world = json.loads((Path(settings.BASE_DIR) / "static" / "data" / "world-110m.json").read_text(encoding="utf-8"))
        known = {c["c"] for c in world["countries"]} | set(world["points"])
        self.assertEqual([c for c, _n, _d in COUNTRIES if c not in known], [])
        for c in world["countries"]:
            self.assertTrue(c["p"] and all(len(ring) >= 4 and len(ring[0]) == 2 for poly in c["p"] for ring in poly), c["n"])
