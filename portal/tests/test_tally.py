"""The LP tally: passed against kept, LP figures against the volume passed, cent lots converted."""

import time
from datetime import date, datetime, timezone
from types import SimpleNamespace as NS
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone as dj_timezone

from clients.tests import make_owner
from mt5.instruments import instrument, lot_value, standard_sizes
from mt5.manager_service import DealInfo, PositionInfo, _FAKE_ACCOUNTS, _FAKE_CONTRACTS, _FAKE_POSITIONS
from mt5.models import GroupMapping, MT5Group
from portal.bridge import lp_name_matches
from portal.lp import LPError, follow_rename, read_account, read_all
from portal.models import LPSnapshot, LPStatement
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


class Terminal:
    """Stands in for the MetaTrader5 library attached to an open LP terminal."""

    def __init__(self, login=1097):
        self.login, self.calls = login, []
        now = int(time.time())
        row = lambda type_, symbol, volume, profit, commission=0.0: NS(type=type_, symbol=symbol, volume=volume, profit=profit, swap=0.0, commission=commission, fee=0.0, time=now)
        self.deals = [row(0, "XAUUSD.1kg.b", 10.0, 100.0, -2.0), row(1, "EURUSD.b", 1.0, 50.0), row(2, "", 0.0, -1000.0), row(4, "", 0.0, -3.0)]

    def initialize(self, path, timeout=0):
        self.calls.append(path)
        return True

    def account_info(self):
        return NS(login=self.login, server="LP-Server", balance=500.0, equity=520.0, profit=20.0)

    def terminal_info(self):
        return NS(connected=True)

    def positions_get(self):
        return [NS(symbol="XAUUSD.1kg.b", type=1, volume=10.0, profit=20.0)]

    def history_deals_get(self, start, end):
        return self.deals

    def symbols_get(self):
        return [NS(name="XAUUSD.1kg.b", trade_contract_size=32.15075, trade_calc_mode=0, trade_tick_size=0.01, trade_tick_value=1.0)]

    def symbol_info(self, name):
        return NS(trade_contract_size={"XAUUSD.1kg.b": 32.15075, "EURUSD.b": 100000.0}[name], trade_calc_mode=0, trade_tick_size=0.01, trade_tick_value=1.0)

    def last_error(self):
        return (1, "")

    def shutdown(self):
        self.calls.append("shutdown")


class InstrumentTests(SimpleTestCase):
    def test_names_on_both_servers(self):
        for name, key in (("EURUSD.cnt", "EURUSD"), ("XAUUSD.1kg.b", "XAUUSD"), ("XAUUSD_10oz.m", "XAUUSD"), ("GC.1kg.G27", "GCG27"),
                          ("GC1ozG27.m", "GCG27"), ("GCG27.a", "GCG27"), ("NQ.Z26", "NQZ26"), ("100GBP.c", "100GBP"), ("JPN225.c", "JPN225")):
            self.assertEqual(instrument(name), key, name)
        for name, key in (("GC_02.vg", "GCG27"), ("SI_03", "SIH27"), ("GC_12", "GCZ26"), ("DINR_11", "DINRX26")):
            self.assertEqual(instrument(name, today=date(2026, 12, 7)), key, name)
        for name, key in (("BTCUSDi", "BTCUSD"), ("DOGEUSDTi", "DOGEUSD"), ("DOGUSD.b", "DOGEUSD"), ("DASHUSD.sc", "DSHUSD"), ("ADS.de", "ADS")):
            self.assertEqual(instrument(name), key, name)
        self.assertEqual(standard_sizes({"XRPUSD.b": 1.0, "XRPUSD.c": 1.0, "XRPUSD.sf": 10000.0})["XRPUSD"], 10000.0)
        self.assertEqual(lot_value(1.0, 1, 0.1, 10.0), 100.0)          # a futures lot stated as 1 but worth 100 per point
        self.assertEqual(lot_value(100000.0, 0, 0.00001, 0.6), 100000.0)
        self.assertEqual(standard_sizes({"XAUUSD.b": 100.0, "XAUUSD_1kg.m": 32.15075, "XAUUSD_1oz.m": 1.0})["XAUUSD"], 100.0)


@override_settings(CRM_MT5_FAKE="1")
class LPTerminalTests(TestCase):
    cfg = {"name": "Moneyplant", "login": "1097", "server": "lp-server", "terminal": r"C:\P4\terminal64.exe"}
    standard = {"XAUUSD": 100.0, "EURUSD": 100000.0}

    def test_reads_figures_without_starting_or_logging_in(self):
        library = Terminal()
        self.assertEqual(read_account(self.cfg, self.standard, library=library, is_open=lambda p: True), 1)
        row = LPStatement.objects.get()
        self.assertEqual((float(row.lots), float(row.result), float(row.money), row.source), (4.22, 145.0, -1000.0, "terminal"))
        held = LPSnapshot.objects.get().positions[0]
        self.assertEqual((held["instrument"], held["side"], held["standard_lots"]), ("XAUUSD", "sell", 3.2151))
        self.assertEqual(library.calls, [self.cfg["terminal"], "shutdown"])

    def test_closed_terminal_or_other_account_is_left_alone(self):
        library = Terminal()
        with self.assertRaisesMessage(LPError, "not open"):
            read_account(self.cfg, self.standard, library=library, is_open=lambda p: False)
        self.assertEqual(library.calls, [])                       # never asked, so never started
        with self.assertRaisesMessage(LPError, "different account"):
            read_account(self.cfg, self.standard, library=Terminal(login=5), is_open=lambda p: True)
        self.assertFalse(LPStatement.objects.exists())
        self.assertEqual(read_all(), [])                          # the simulated server never touches real terminals

    def test_renaming_an_lp_does_not_count_it_twice(self):
        read_account(self.cfg, self.standard, library=Terminal(), is_open=lambda p: True)
        renamed = {**self.cfg, "name": "Moneyplant FX"}
        follow_rename(renamed)
        read_account(renamed, self.standard, library=Terminal(), is_open=lambda p: True)
        self.assertEqual(list(LPStatement.objects.values_list("lp_name", flat=True)), ["Moneyplant FX"])
        self.assertEqual(list(LPSnapshot.objects.values_list("lp_name", flat=True)), ["Moneyplant FX"])


@override_settings(CRM_MT5_FAKE="1")
class BridgeTests(TallyTests):
    """With the bridge: a B-book trade that carries an LP ticket is not counted as passed."""

    def bridge_rows(self):
        row = lambda i, ticket, units, book, lp, profit: {"ID": str(i), "PlatformEntityID": str(ticket), "Volume": units, "ContractSize": 100000.0,
                                                          "BookType": book, "LPName": lp, "BrokerProfit": profit}
        # deal 1: 2 lots, A-book to "Prime". deal 3: 3 lots, kept (though it will carry an LP ticket). deal 5 etc. not in the bridge.
        return [row(1, 1, 200000.0, 2, "Prime", 12.0), row(2, 3, 150000.0, 2, "Prime", 1.0), row(3, 3, 150000.0, 1, "Bbook", 90.0)]

    def run_with_bridge(self):
        _FAKE_ACCOUNTS[2]["deals"][0].external_id = "T-1"
        with mock.patch("portal.bridge.configured", return_value=True), mock.patch("portal.bridge.deals", return_value=self.bridge_rows()):
            return compute(None, None)

    def test_books_lp_and_result(self):
        d = self.run_with_bridge()
        t, lp = d["totals"], d["lp"]
        self.assertEqual((round(t["passed_lots"], 2), round(t["kept_lots"], 2)), (3.5, 3.5))   # 2 + half of the split 3 lots
        self.assertTrue(lp["bridge"])
        self.assertEqual(round(lp["bridge_profit"], 2), 103.0)                                  # the bridge's own figure, undivided
        self.assertEqual((lp["a_gain"], lp["total"], round(lp["b_gain"], 2)), (None, None, round(-t["kept_result"], 2)))
        prime = d["providers"][0]
        self.assertEqual((prime["name"], round(prime["sent"], 2), prime["lots"]), ("Prime", 3.5, None))

    def test_statements_replace_coverage_and_a_gap_is_flagged(self):
        today = datetime.now(timezone.utc).date()
        LPStatement.objects.create(lp_name="Prime Markets", day=today, lots=3.5, result=7)
        d = self.run_with_bridge()
        prime = d["providers"][0]
        self.assertEqual((prime["account"], round(prime["difference"], 2), prime["result"]), ("Prime Markets", 0.0, 7.0))

    def test_open_positions_tally_and_page(self):
        with mock.patch("portal.bridge.configured", return_value=True), mock.patch("portal.bridge.deals", side_effect=__import__("portal.bridge").bridge.BridgeError("down")):
            d = compute(None, None)
        self.assertFalse(d["lp"]["bridge"])
        self.assertEqual(d["bridge_error"], "down")


@override_settings(CRM_MT5_FAKE="1")
class GatewayLotsTests(BridgeTests):
    """Lots that left by an MT5 gateway, outside the bridge, are counted for the account that traded the instrument."""

    def test_books_lp_and_result(self):
        today = datetime.now(timezone.utc).date()
        _FAKE_ACCOUNTS[1]["deals"][1].gateway = "GW"            # 1 lot EURUSD, not in these bridge rows
        LPStatement.objects.create(lp_name="Lunaro", day=today, lots=1, result=3, by_symbol={"EURUSD": [1, 3]})
        d = self.run_with_bridge()
        row = next(p for p in d["providers"] if p["account"] == "Lunaro")
        self.assertEqual((row["name"], round(row["sent"], 2), round(row["difference"], 2)), ("MT5 gateway", 1.0, 0.0))

    def test_statements_replace_coverage_and_a_gap_is_flagged(self):
        _FAKE_ACCOUNTS[1]["deals"][1].gateway = "GW"
        d = self.run_with_bridge()
        self.assertIn("Symbol EURUSD (sent by gateway GW)", [p["name"] for p in d["providers"]])     # nobody traded it: stays visible

    def test_open_positions_tally_and_page(self):
        pass


@override_settings(CRM_MT5_FAKE="1")
class PerLPSymbolTests(BridgeTests):
    def test_books_lp_and_result(self):
        today = datetime.now(timezone.utc).date()
        LPStatement.objects.create(lp_name="Prime Markets", day=today, lots=3, result=7, by_symbol={"EURUSD": [3, 7]})
        LPSnapshot.objects.create(lp_name="Prime Markets", read_at=dj_timezone.now(),
                                  positions=[{"instrument": "EURUSD", "side": "buy", "standard_lots": 1.5}])
        _FAKE_ACCOUNTS[1]["deals"][0].entry, _FAKE_ACCOUNTS[1]["deals"][0].position_id = 0, 70      # deal 1 opened a position, A-book to Prime
        _FAKE_POSITIONS[1] = [PositionInfo(ticket=70, symbol="EURUSD.a", side="buy", volume_lots=2.0, price_open=1, price_current=1,
                                           profit=0, swap=0, opened_at=int(time.time()), login=1)]
        d = self.run_with_bridge()
        prime = next(g for g in d["per_lp"] if g["name"] == "Prime Markets")
        row = prime["rows"][0]
        self.assertEqual((prime["bridge_name"], row["symbol"], round(row["sent"], 2), row["there"], round(row["difference"], 2), row["result"]),
                         ("Prime", "EURUSD", 3.5, 3.0, 0.5, 7.0))
        self.assertEqual((row["clients"], row["holds"], row["uncovered"], prime["gaps"]), (2.0, 1.5, 0.5, 1))
        coverage = next(g for g in d["per_lp"] if g["name"] == "MT5 coverage 3")      # the coverage account counts too
        self.assertEqual((coverage["connected"], coverage["there"], coverage["result"]), (True, 2.0, 100.0))

    def test_statements_replace_coverage_and_a_gap_is_flagged(self):
        d = self.run_with_bridge()
        prime = next(g for g in d["per_lp"] if g["name"] == "Prime")
        self.assertEqual((prime["connected"], prime["there"], prime["rows"][0]["there"]), (False, None, None))

    def test_open_positions_tally_and_page(self):
        owner = make_owner(get_user_model().objects.create_user("o2", password="p" * 12, is_staff=True))
        self.client.force_login(owner)
        with mock.patch("portal.bridge.configured", return_value=True), mock.patch("portal.bridge.deals", return_value=self.bridge_rows()):
            self.assertContains(self.client.get(reverse("lp_tally")), "Symbols, for each LP")
            self.assertContains(self.client.get(reverse("lp_tally") + "?csv=1"), "liquidity provider,symbol")


class LPNameTests(SimpleTestCase):
    def test_bridge_names_find_their_accounts(self):
        self.assertTrue(lp_name_matches("Money Plant", "MoneyplantFx-Server"))
        self.assertTrue(lp_name_matches("Internal Coverage 1003", "MT5 coverage 1003"))
        self.assertTrue(lp_name_matches("SGFX", "Spectra Global", alias="SGFX"))
        self.assertFalse(lp_name_matches("Scope", "Spectra Global"))
