"""The LP tally: passed against kept, LP figures against the volume passed, cent lots converted."""

import time
from datetime import datetime, timezone

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.tests import make_owner
from mt5.manager_service import DealInfo, PositionInfo, _FAKE_ACCOUNTS, _FAKE_CONTRACTS, _FAKE_POSITIONS
from mt5.models import GroupMapping, MT5Group
from portal.models import LPStatement
from portal.tally import compute


def deal(ticket, symbol, lots, profit=0.0, commission=0.0, gateway="", position=0, entry=1):
    return DealInfo(ticket=ticket, time=int(time.time()), action=0, entry=entry, symbol=symbol, volume_lots=lots, price=1, profit=profit,
                    swap=0.0, commission=commission, comment="", position_id=position, gateway=gateway)


@override_settings(CRM_MT5_FAKE="1")
class TallyTests(TestCase):
    def setUp(self):
        saved = (dict(_FAKE_ACCOUNTS), dict(_FAKE_POSITIONS), dict(_FAKE_CONTRACTS))
        for store in (_FAKE_ACCOUNTS, _FAKE_POSITIONS, _FAKE_CONTRACTS):
            store.clear()

        def restore():
            for store, old in zip((_FAKE_ACCOUNTS, _FAKE_POSITIONS, _FAKE_CONTRACTS), saved):
                store.clear(); store.update(old)
        self.addCleanup(restore)
        _FAKE_CONTRACTS.update({"EURUSD.a": 100000.0, "EURUSD.b": 100000.0, "EURUSD.cnt": 1000.0})
        for name, kind, book in (("real\\A", "live", "A"), ("real\\B", "live", "B"), ("coverage\\lp", "coverage", ""), ("demo\\d", "demo", "")):
            group = MT5Group.objects.create(name=name, currency="USD")
            GroupMapping.objects.create(group=group, kind=kind, book=book)
        self.account(1, "real\\A", deal(1, "EURUSD.a", 2.0, profit=100, commission=-10, gateway="LP"), deal(2, "EURUSD.a", 1.0, profit=5))
        self.account(2, "real\\B", deal(3, "EURUSD.b", 3.0, profit=-200), deal(4, "EURUSD.cnt", 100.0))
        self.account(3, "coverage\\lp", deal(5, "EURUSD.a", 2.0, profit=104, commission=-4))
        self.account(4, "demo\\d", deal(6, "EURUSD.b", 50.0, profit=999))

    def account(self, login, group, *deals):
        _FAKE_ACCOUNTS[login] = {"name": f"acc {login}", "email": "", "group": group, "leverage": 100, "balance": 1000.0, "credit": 0.0, "deals": list(deals)}

    def test_books_lp_and_result(self):
        d = compute(None, None)
        t, lp = d["totals"], d["lp"]
        self.assertEqual((round(t["passed_lots"], 2), round(t["kept_lots"], 2)), (2.0, 5.0))      # 100 cent lots are 1 standard lot
        self.assertEqual((t["passed_result"], t["kept_result"]), (90.0, -195.0))
        self.assertEqual((lp["b_gain"], lp["result"], lp["a_gain"], lp["total"], lp["complete"]), (195.0, 100.0, 10.0, 205.0, True))
        checks = {c["title"]: c["ok"] for c in d["checks"]}
        self.assertFalse(checks["A-book groups: every trade reached the LP"])      # the 1 lot with no LP ticket
        self.assertTrue(checks["B-book groups: nothing sent to the LP"])

    def test_statements_replace_coverage_and_a_gap_is_flagged(self):
        today = datetime.now(timezone.utc).date()
        LPStatement.objects.create(lp_name="Prime", day=today, lots=1, result=50)
        lp = compute(today, today)["lp"]
        self.assertEqual((lp["source"], lp["result"], lp["complete"], lp["gap"]), ("LP statements", 50.0, False, 1.0))
        self.assertEqual((lp["a_gain"], lp["total"]), (None, None))

    def test_open_positions_tally_and_page(self):
        _FAKE_ACCOUNTS[1]["deals"].append(deal(7, "EURUSD.a", 1.5, gateway="LP", position=70, entry=0))
        _FAKE_POSITIONS[1] = [PositionInfo(ticket=70, symbol="EURUSD.a", side="buy", volume_lots=1.5, price_open=1, price_current=1, profit=0, swap=0, opened_at=int(time.time()), login=1)]
        _FAKE_POSITIONS[3] = [PositionInfo(ticket=71, symbol="EURUSD.a", side="buy", volume_lots=1.0, price_open=1, price_current=1, profit=0, swap=0, opened_at=int(time.time()), login=3)]
        row = compute(None, None)["open"][0]
        self.assertEqual((row["symbol"], row["passed"], row["coverage"], row["difference"]), ("EURUSD", 1.5, 1.0, 0.5))
        owner = make_owner(get_user_model().objects.create_user("o", password="p" * 12, is_staff=True))
        self.client.force_login(owner)
        self.assertContains(self.client.get(reverse("lp_tally")), "Lots passed to LP")
        self.client.post(reverse("lp_tally"), {"lp_name": "Prime", "day": "2026-01-05", "lots": "3", "result": "-20"})
        self.client.post(reverse("lp_tally"), {"lp_name": "Prime", "day": "2026-01-05", "lots": "4", "result": "-25"})
        self.assertEqual(list(LPStatement.objects.values_list("lots", "result")), [(4, -25)])
        self.assertEqual(self.client.get(reverse("lp_tally") + "?csv=1")["Content-Type"], "text/csv")
