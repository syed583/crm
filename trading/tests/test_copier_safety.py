"""A copied trade must close when the master closes it, even days later or after a refused first try."""

from decimal import Decimal
from unittest import mock

from django.test import override_settings

from mt5.manager_service import FakeManagerService, ManagerServiceError, _FAKE_ACCOUNTS, _FAKE_POSITIONS
from trading.copier import run_once
from trading.models import Strategy
from trading.services import follow
from trading.tests.test_fee_safety import Base


class CopierBase(Base):
    """A follower, and a leader position just opened."""

    def setUp(self):
        super().setUp()
        self.s = Strategy.objects.create(client=self.leader, account=self.leader.acc, name="Alpha", status="active")
        self.sub = follow(self.s, self.other, self.other.acc, mode="ratio", ratio=Decimal("1"), max_lot=Decimal("5"))
        self.svc = FakeManagerService()
        self.ticket = self.svc.open_position(self.leader.acc.login, "EURUSD", "buy", 1.0, "m")

    def held(self):
        return len(_FAKE_POSITIONS.get(self.other.acc.login, []))

    def age_master_deals(self, seconds):
        for d in _FAKE_ACCOUNTS[self.leader.acc.login]["deals"]:
            d.time -= seconds


@override_settings(CRM_MT5_FAKE="1")
class CopierSafetyTests(CopierBase):
    def test_close_days_after_the_open(self):
        run_once(execute=True)
        self.age_master_deals(3 * 86400)
        self.svc.close_position(self.leader.acc.login, self.ticket, "m")
        run_once(execute=True)
        self.assertEqual(self.held(), 0)

    def test_refused_close_is_tried_again(self):
        run_once(execute=True)
        self.svc.close_position(self.leader.acc.login, self.ticket, "m")
        with mock.patch.object(FakeManagerService, "close_position", side_effect=ManagerServiceError("market closed")):
            self.assertEqual(run_once(execute=True)["errors"], 1)
        self.assertEqual(self.held(), 1)
        self.assertEqual(run_once(execute=True)["closed"], 1)
        self.assertEqual(self.held(), 0)
        self.assertEqual(run_once(execute=True)["closed"], 0)

    def test_an_old_open_is_not_copied_late(self):
        self.age_master_deals(3600)
        run_once(execute=True)
        self.assertEqual(self.held(), 0)
        self.assertEqual(self.sub.events.get().result, "too old to copy")
