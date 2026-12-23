from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class SecurityHeadersTests(TestCase):
    def test_every_page_has_the_browser_permissions_and_frame_rules(self):
        r = self.client.get(reverse("login"))
        self.assertIn("camera=(self)", r.headers["Permissions-Policy"])
        self.assertIn("geolocation=()", r.headers["Permissions-Policy"])
        self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
        self.assertIn("object-src 'none'", r.headers["Content-Security-Policy"])

    def test_a_signed_in_page_is_never_stored(self):
        user = get_user_model().objects.create_user("someone", password="p" * 12, is_staff=True)
        self.client.force_login(user)
        r = self.client.get(reverse("dashboard"), follow=True)
        self.assertIn("no-store", r.headers.get("Cache-Control", ""))
