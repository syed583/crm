"""The live check runs end to end, passes on a healthy CRM, finds a planted leak, and removes its test users."""

import os
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from clients.models import Client


@override_settings(CRM_MT5_FAKE="1")
class LiveCheckTests(TestCase):
    def run_check(self, *args):
        out = StringIO()
        call_command("live_check", "--skip-mt5", *args, stdout=out)
        return out.getvalue()

    def test_a_healthy_crm_passes_and_the_test_users_are_deleted(self):
        out = self.run_check()
        self.assertIn("OK      client is refused staff pages", out)
        self.assertIn("OK      Sales is refused Owner, money and settings pages", out)
        self.assertIn("OK      owner logs in with email/username and password", out)
        self.assertIn("nothing found", out)
        self.assertIn("RESULT: all checks passed", out, out)
        self.assertFalse(get_user_model().objects.filter(username__startswith="livecheck-").exists())
        self.assertFalse(Client.objects.filter(user__username__startswith="livecheck-").exists())

    def test_a_secret_shown_on_a_page_is_reported_by_name_only(self):
        with mock.patch.dict(os.environ, {"CRM_SECRET_KEY_TEST_LEAK": "Live Check"}):     # text that does appear on pages
            out = self.run_check()
        self.assertIn("FOUND: CRM_SECRET_KEY_TEST_LEAK on", out)
        self.assertNotIn("Live Check on", out)
        self.assertIn("check(s) failed", out)

    def test_keep_leaves_the_test_users_switched_off(self):
        self.run_check("--keep")
        users = get_user_model().objects.filter(username__startswith="livecheck-")
        self.assertEqual(users.count(), 3)
        self.assertFalse(any(u.is_active for u in users))
