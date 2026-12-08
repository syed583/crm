"""The owner's switch: off copies nothing new, but never leaves a follower holding a copied trade."""

from unittest import mock

from django.conf import settings
from django.test import override_settings

from core.models import Setting
from mt5.manager_service import LiveManagerService, ManagerServiceError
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

    def test_the_mt5_side_obeys_the_same_switch(self):
        svc = object.__new__(LiveManagerService)          # no connection: only the gate before one is tried
        svc.sdk = None
        with mock.patch.object(LiveManagerService, "_market_price", side_effect=ManagerServiceError("past the gate")):
            def says(position=0):
                with self.assertRaises(ManagerServiceError) as caught:
                    svc._dealer_request(1, "EURUSD", "buy", 0.01, "c", position)
                return str(caught.exception)
            self.assertIn("is off", says())
            Setting.set("copier_on", "1")
            self.assertEqual(says(), "past the gate")
            copier.run_once()                             # a copy is now open
            Setting.set("copier_on", "0")
            self.assertIn("is off", says())               # no new trade
            self.assertEqual(says(position=5), "past the gate")      # but a copied one may still be closed

    def test_waits_past_an_old_first_price(self):
        old, fresh = mock.Mock(datetime=100, bid=1.0, ask=1.1), mock.Mock(datetime=10_000, bid=1.2, ask=1.3)
        svc = object.__new__(LiveManagerService)
        svc.manager = mock.Mock(**{"TickLast.side_effect": [None, old, fresh]})
        with mock.patch.object(LiveManagerService, "_load_symbols"), mock.patch.object(LiveManagerService, "server_time", return_value=10_005):
            self.assertEqual(svc._market_price(1, "EURUSD", "buy"), 1.3)
