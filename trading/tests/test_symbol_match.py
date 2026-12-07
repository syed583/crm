"""Followers whose account type names symbols differently still copy; anything unclear is refused, not guessed."""

from unittest import mock

from django.test import SimpleTestCase, override_settings

from mt5.manager_service import ManagerServiceError, _FAKE_ACCOUNTS, _FAKE_POSITIONS, _FAKE_SYMBOLS, pick_symbol
from trading.copier import run_once
from trading.tests.test_copier_safety import CopierBase

STD, CENT = (100000.0, "USD"), (1000.0, "USD")


class PickTests(SimpleTestCase):
    def test_cases_found_on_the_server(self):
        self.assertEqual(pick_symbol("EURUSD.c", STD, {"EURUSD.c": STD, "EURUSD.b": STD}), "EURUSD.c")
        self.assertEqual(pick_symbol("EURUSD.c", STD, {"EURUSD.sc": STD}), "EURUSD.sc")
        gold = (100.0, "USD")
        self.assertEqual(pick_symbol("XAUUSD.c", gold, {"XAUUSD.m": gold, "XAUUSD.ma2": gold, "EURUSD.m": STD}), "XAUUSD.m")
        self.assertEqual(pick_symbol("XAUUSD.24_7.sc", gold, {"XAUUSD.sc": gold, "XAUUSD.24_7.b": gold}), "XAUUSD.24_7.b")

    def test_refuses_instead_of_guessing(self):
        for available, why in (({}, "has no EURUSD"), ({"EURUSD.cnt": CENT}, "different contract size"),
                               ({"EURUSD.s": STD, "EURUSD.m": STD}, "several symbols"), ({"GBPUSD.b": STD}, "has no EURUSD")):
            with self.assertRaisesMessage(ManagerServiceError, why):
                pick_symbol("EURUSD.c", STD, available)


@override_settings(CRM_MT5_FAKE="1")
class CopyAcrossAccountTypesTests(CopierBase):
    def group_has(self, symbols):
        _FAKE_ACCOUNTS[self.other.acc.login]["group"] = "other-type"
        patcher = mock.patch.dict(_FAKE_SYMBOLS, {"other-type": symbols})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_copied_under_the_follower_name_and_closed(self):
        self.group_has({"EURUSD.b": STD})
        run_once(execute=True)
        self.assertEqual([p.symbol for p in _FAKE_POSITIONS[self.other.acc.login]], ["EURUSD.b"])
        self.assertEqual(self.sub.events.get().result, "opened as EURUSD.b")
        self.svc.close_position(self.leader.acc.login, self.ticket, "m")
        run_once(execute=True)
        self.assertEqual(self.held(), 0)

    def test_cent_account_is_not_copied(self):
        self.group_has({"EURUSD.cnt": CENT})
        self.assertEqual(run_once(execute=True)["errors"], 1)
        self.assertEqual(self.held(), 0)
        self.assertIn("contract size", self.sub.events.get().result)
