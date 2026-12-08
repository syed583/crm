"""The owner's switch: off copies nothing new, but never leaves a follower holding a copied trade."""

from django.conf import settings
from django.test import override_settings

from core.models import Setting
from core.scheduler import take_lock
from trading import copier
from trading.models import CopyEvent, Strategy
from trading.tests.test_copier_safety import CopierBase


@override_settings(CRM_MT5_FAKE="1")
class CopySwitchTests(CopierBase):
    def test_off_then_on_then_off_again(self):
        self.assertFalse(copier.switched_on())
        self.assertIsNone(copier.tick())                       # off and nothing open: MT5 is not even asked
        Setting.set("copier_on", "1")
        self.assertEqual(copier.tick()["opened"], 1)
        Setting.set("copier_on", "0")
        self.assertTrue(copier.open_copies())
        self.svc.close_position(self.leader.acc.login, self.ticket, "m")
        self.assertEqual(copier.tick()["closed"], 1)           # off, yet the copied trade is closed with the trader's
        self.assertFalse(copier.open_copies())
        self.assertIsNone(copier.tick())

    def test_paused_trader_opens_nothing_but_closes_follow(self):
        Setting.set("copier_on", "1")
        copier.run_once()
        Strategy.objects.update(status=Strategy.Status.PAUSED)
        self.svc.open_position(self.leader.acc.login, "GBPUSD", "buy", 1.0, "m")
        self.svc.close_position(self.leader.acc.login, self.ticket, "m")
        r = copier.run_once()
        self.assertEqual((r["opened"], r["closed"]), (0, 1))
        self.assertEqual(CopyEvent.objects.get(action="open", symbol="GBPUSD").result, "trader paused")

    def test_only_one_pass_at_a_time(self):
        Setting.set("copier_on", "1")
        held = take_lock(settings.COPIER_LOCK)
        self.addCleanup(held.close)
        self.assertEqual(copier.run_once()["error"], "another copier pass is running")
        self.assertFalse(CopyEvent.objects.exists())
