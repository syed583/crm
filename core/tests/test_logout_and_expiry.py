from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from clients.tests import make_owner


class LogoutAndExpiryTests(TestCase):
    def setUp(self):
        self.user = make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True))
        self.client.force_login(self.user)

    def test_a_signed_in_person_sees_the_page_and_a_signed_out_one_goes_to_login(self):
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.client.post(reverse("logout"))
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])

    def test_logging_out_ends_the_session_on_the_server_so_a_copied_cookie_is_dead(self):
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertTrue(Session.objects.filter(session_key=key).exists())
        self.client.post(reverse("logout"))
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.client.cookies[settings.SESSION_COOKIE_NAME] = key           # somebody replays the old cookie
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])

    def test_an_expired_session_sends_the_person_to_login(self):
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        Session.objects.filter(session_key=key).update(expire_date=timezone.now() - timedelta(minutes=1))
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])

    def test_the_session_lasts_hours_not_days_and_ends_with_the_browser(self):
        self.assertLessEqual(settings.SESSION_COOKIE_AGE, 12 * 3600)
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)
