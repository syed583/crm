from django.test import TestCase, override_settings

from core.models import Setting
from core.scheduler import run_if_due


@override_settings(CRM_MT5_FAKE="1")
class SchedulerTests(TestCase):
    def test_runs_when_due_and_can_be_switched_off(self):
        self.assertTrue(run_if_due())
        self.assertIn("partners:", Setting.get("jobs_report"))
        self.assertFalse(run_if_due())                    # not again straight away
        Setting.set("jobs_started_at", "0")
        Setting.set("auto_jobs_minutes", "0")
        self.assertFalse(run_if_due())
