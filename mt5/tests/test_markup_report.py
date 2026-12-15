"""mt5/markup_report.py and manage.py markup_report: a read-only memo of the spread markup in the MT5 group settings."""

from contextlib import contextmanager
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from mt5 import markup_report as mr
from mt5.manager_service import DealInfo

GOLD = "Symbols-M\\Metals-M\\XAUUSD.m"
EUR = "Symbols-M\\Forex-M\\EURUSD.m"
SPECS = {"XAUUSD.m": {"path": GOLD, "digits": 2, "point": 0.01, "tick_size": 0.01, "tick_value": 1.0, "contract": 100.0, "diff": 0, "balance": 0},
         "EURUSD.m": {"path": EUR, "digits": 5, "point": 0.00001, "tick_size": 0.00001, "tick_value": 0.0, "contract": 100000.0, "diff": 4, "balance": 50}}


def entry(path, diff=16, balance=50, diff_default=False, balance_default=False, depth=True, limit=0):
    return {"path": path, "diff_default": diff_default, "diff": diff, "balance_default": balance_default, "balance": balance, "depth": depth, "depth_limit": limit}


def deal(n, login, action, symbol="XAUUSD.m", lots=1.0, rate=1.0, gateway=0.0):
    return DealInfo(ticket=n, time=1_700_000_000 + n, action=action, entry=0, symbol=symbol, volume_lots=lots, price=2000.0, profit=0.0, swap=0.0, commission=0.0, comment="",
                    login=login, price_gateway=gateway, rate_profit=rate, contract_size=100.0, digits=2)


def acct(group, book="B", currency="USD", kind="real"):
    return {"group": group, "book": book, "currency": currency, "kind": kind}


GROUPS = {"real\\A": [entry(GOLD), entry("Symbols-M\\Forex-M\\*", diff=0, balance=50)], "real\\B": [entry(GOLD), entry("Symbols-M\\Forex-M\\*", diff=0, balance=50)]}


class CalibrationTests(SimpleTestCase):
    def reading(self, raw):
        return mr.calibrate({"real\\A": [entry(GOLD, 16, raw)]}, SPECS)

    def test_the_known_example_tells_how_the_balance_is_stored(self):
        self.assertEqual(self.reading(50)["name"], "percent to bid")
        self.assertEqual(self.reading(8)["name"], "points to bid")
        self.assertEqual(self.reading(0)["name"], "signed percent, 0 is even")

    def test_without_the_example_or_with_a_number_that_fits_nothing_no_reading_is_chosen(self):
        self.assertIsNone(mr.calibrate({"real\\A": [entry(EUR, 16, 50)]}, SPECS)["name"])
        self.assertIsNone(mr.calibrate({"real\\A": [entry(GOLD, 16, 33)]}, SPECS)["name"])
        self.assertIsNone(mr.calibrate({"real\\A": [entry(GOLD, 16, 50)], "real\\B": [entry(GOLD, 16, 8)]}, SPECS)["name"])     # two groups, two meanings
        self.assertIsNone(mr.calibrate({"real\\A": [entry(GOLD, 16, 50)]}, {})["name"])
        self.assertIsNone(mr.calibrate({"real\\A": [entry(GOLD, 16, 50, diff_default=True)]}, SPECS)["name"])


class MarkupMathTests(SimpleTestCase):
    cal = {"name": "percent to bid", "raw": [50], "note": "test"}

    def run_build(self, deals, accounts, groups=None, symbols=None, cal=None):
        return mr.build(groups or GROUPS, symbols or SPECS, deals, accounts, cal or self.cal)

    def test_markup_is_difference_times_point_times_share_times_contract_times_lots_times_rate(self):
        r = self.run_build([deal(1, 1001, 0, lots=2.0), deal(2, 1001, 1, lots=2.0)], {1001: acct("real\\B", "B")})
        # 16 points x 0.01 x 0.5 x 100 x 2 lots x 1.0 = 16.00 on each side
        self.assertEqual([round(x["usd"], 2) for x in r["rows"]], [32.0])
        self.assertEqual((r["totals"]["B"]["deals"], round(r["totals"]["B"]["lots"], 2), round(r["totals"]["B"]["usd"], 2)), (2, 4.0, 32.0))
        self.assertEqual(r["totals"]["A"]["usd"], 0.0)

    def test_a_deal_goes_to_the_book_of_its_group_and_a_mixed_account_by_the_lp_price(self):
        r = self.run_build([deal(1, 1, 0), deal(2, 2, 0), deal(3, 3, 0, gateway=2000.1), deal(4, 3, 0)],
                           {1: acct("real\\A", "A"), 2: acct("real\\B", "B"), 3: acct("real\\B", "mixed")})
        self.assertEqual((r["totals"]["A"]["deals"], r["totals"]["B"]["deals"]), (2, 2))

    def test_the_conversion_rate_of_the_deal_is_used(self):
        r = self.run_build([deal(1, 1, 0, rate=0.5)], {1: acct("real\\B")})
        self.assertEqual(round(r["totals"]["B"]["usd"], 2), 4.0)                           # 8 per lot x 0.5
        r = self.run_build([deal(1, 1, 0, rate=0.0)], {1: acct("real\\B")})
        self.assertEqual((r["totals"]["B"]["usd"], r["left_out"]["no_rate"]["deals"]), (0.0, 1))

    def test_use_default_spread_takes_the_symbols_own_difference(self):
        groups = {"real\\B": [entry("Symbols-M\\Forex-M\\*", diff=99, diff_default=True, balance_default=True)]}
        r = self.run_build([deal(1, 1, 0, "EURUSD.m", lots=1.0)], {1: acct("real\\B")}, groups=groups)
        # the symbol says 4 points, balance 50: 4 x 0.00001 x 0.5 x 100000 x 1 lot = 2.00
        self.assertEqual(round(r["totals"]["B"]["usd"], 2), 2.0)
        self.assertEqual(r["settings"][0]["diff_eff"], 4)

    def test_demo_other_currency_and_non_trade_deals_are_left_out(self):
        r = self.run_build([deal(1, 1, 0), deal(2, 2, 0), deal(3, 3, 0), deal(4, 4, 2)],
                           {1: acct("real\\B", kind="demo"), 2: acct("real\\B", currency="USC"), 3: acct("real\\B"), 4: acct("real\\B")})
        self.assertEqual(r["totals"]["B"]["deals"], 1)

    def test_a_balance_that_is_not_even_is_listed_but_left_out_of_the_totals(self):
        groups = {"real\\B": [entry(GOLD, 16, 25)]}
        r = self.run_build([deal(1, 1, 0)], {1: acct("real\\B")}, groups=groups)
        self.assertEqual((r["totals"]["B"]["usd"], r["left_out"]["unconfirmed"]["deals"]), (0.0, 1))
        self.assertIn("not confirmed", r["rows"][0]["status"])

    def test_an_unknown_reading_leaves_every_priced_setting_out_but_a_zero_difference_is_zero(self):
        cal = {"name": None, "raw": [], "note": "no example"}
        r = self.run_build([deal(1, 1, 0), deal(2, 1, 0, "EURUSD.m")], {1: acct("real\\B")}, cal=cal)
        self.assertEqual(r["totals"]["B"]["deals"], 1)                                      # the EURUSD.m setting says 0 points
        self.assertEqual(r["left_out"]["unconfirmed"]["deals"], 1)

    def test_missing_values_are_listed_and_no_markup_is_worked_out_for_them(self):
        specs = dict(SPECS, **{"NOCONTRACT": dict(SPECS["XAUUSD.m"], path="Symbols-M\\Metals-M\\NOCONTRACT", contract=0.0),
                               "BADPOINT": dict(SPECS["XAUUSD.m"], path="Symbols-M\\Metals-M\\BADPOINT", point=0.5)})
        groups = {"real\\B": [entry(GOLD), entry("Symbols-M\\Metals-M\\*")]}
        deals = [deal(1, 1, 0, "NOCONTRACT"), deal(2, 1, 0, "UNKNOWN"), deal(3, 1, 0, "XAUUSD.m"), deal(4, 1, 0, "BADPOINT"), deal(5, 2, 0)]
        r = self.run_build(deals, {1: acct("real\\B"), 2: acct("real\\Z")}, groups=groups, symbols=specs)
        self.assertEqual(r["missing"]["NOCONTRACT"], ["contract size"])
        self.assertEqual(r["missing"]["UNKNOWN"], ["not on the symbol list"])
        self.assertEqual(r["missing"]["BADPOINT"], ["point does not match digits"])
        self.assertEqual(r["missing"]["group real\\Z"], ["settings not read"])
        self.assertEqual(round(r["totals"]["B"]["usd"], 2), 8.0)                            # only the gold deal counted
        self.assertEqual(r["left_out"]["missing"]["deals"], 4)

    def test_a_symbol_no_setting_covers_is_missing(self):
        r = self.run_build([deal(1, 1, 0)], {1: acct("real\\B")}, groups={"real\\B": [entry(EUR)]})
        self.assertEqual(r["missing"]["XAUUSD.m"], ["no setting in group real\\B"])

    def test_the_first_covering_setting_wins(self):
        groups = {"real\\B": [entry("Symbols-M\\Metals-M\\*", diff=32), entry(GOLD, diff=16)]}
        r = self.run_build([deal(1, 1, 0)], {1: acct("real\\B")}, groups=groups)
        self.assertEqual(round(r["totals"]["B"]["usd"], 2), 16.0)

    def test_the_same_setting_check_compares_a_book_groups_with_b_book_groups(self):
        groups = {"real\\A": [entry(GOLD, 16)], "real\\B": [entry(GOLD, 16)], "real\\C": [entry(GOLD, 20)]}
        r = self.run_build([deal(1, 1, 0), deal(2, 2, 0)], {1: acct("real\\A", "A"), 2: acct("real\\B", "B")}, groups=groups)
        self.assertEqual(r["same"], [("XAUUSD.m", "same")])
        r = self.run_build([deal(1, 1, 0), deal(2, 3, 0)], {1: acct("real\\A", "A"), 3: acct("real\\C", "B")}, groups=groups)
        self.assertEqual(r["same"], [("XAUUSD.m", "different")])
        r = self.run_build([deal(1, 1, 0)], {1: acct("real\\A", "A")}, groups=groups)
        self.assertEqual(r["same"], [("XAUUSD.m", "only one book traded it")])


class ReportTextTests(SimpleTestCase):
    def test_the_text_is_labelled_unverified_and_carries_no_login(self):
        cal = {"name": "percent to bid", "raw": [50], "note": "fits"}
        r = mr.build(GROUPS, SPECS, [deal(1, 777000555, 0)], {777000555: acct("real\\B")}, cal)
        text = mr.render(r, "2026-09-01", "2026-12-12")
        self.assertIn("UNVERIFIED, pending Tools for Brokers confirmation", text)
        for part in ("1. Settings", "2. Markup per symbol and group", "3. Totals per book", "4. Symbols and groups with missing values", "5. Do A-book and B-book"):
            self.assertIn(part, text)
        self.assertIn("XAUUSD.m", text)
        self.assertIn("Market depth", text)
        self.assertIn("0.01 ", text)                                                        # the point size in plain digits, not 1e-05
        self.assertNotIn("e-0", text)
        self.assertIn("Tick size", text)
        self.assertIn("Tick value", text)
        self.assertNotIn("777000555", text)


class FakeEntry:
    def __init__(self, path, diff, balance, flags=1, limit=0, dd=False, bd=False):
        self.Path, self.SpreadDiff, self.SpreadDiffBalance, self.PermissionsFlags, self.BookDepthLimit = path, diff, balance, flags, limit
        self.SpreadDiffDefault, self.SpreadDiffBalanceDefault = dd, bd


class FakeGroup:
    def __init__(self, name, entries):
        self.Group, self._e = name, entries

    def SymbolTotal(self):
        return len(self._e)

    def SymbolNext(self, i):
        return self._e[i]


class FakeSymbol:
    def __init__(self, name, spec):
        self.Symbol, self.Path, self.Digits, self.Point, self.TickSize, self.TickValue = name, spec["path"], spec["digits"], spec["point"], spec["tick_size"], spec["tick_value"]
        self.ContractSize, self.SpreadDiff, self.SpreadDiffBalance = spec["contract"], spec["diff"], spec["balance"]


class ReadOnlyApi:
    """Has only the four read calls: any other call (a write) would fail with AttributeError."""
    def __init__(self):
        self.groups = [FakeGroup("real\\B", [FakeEntry(GOLD, 16, 50, flags=1, limit=0), FakeEntry("Symbols-M\\Forex-M\\*", 4, 0, flags=0, limit=5, dd=True)]), FakeGroup("real\\X", [])]
        self.symbols = [FakeSymbol(n, s) for n, s in SPECS.items()]

    def GroupTotal(self):
        return len(self.groups)

    def GroupNext(self, i):
        return self.groups[i]

    def SymbolTotal(self):
        return len(self.symbols)

    def SymbolNext(self, i):
        return self.symbols[i]


class ReadingTests(SimpleTestCase):
    def test_settings_and_specifications_are_read_with_read_calls_only(self):
        api = ReadOnlyApi()
        groups, symbols = mr.read_groups(api, {"real\\B"}), mr.read_symbols(api)
        self.assertEqual(list(groups), ["real\\B"])
        gold, fx = groups["real\\B"]
        self.assertEqual((gold["diff"], gold["balance"], gold["depth"], gold["depth_limit"], gold["diff_default"]), (16, 50, True, 0, False))
        self.assertEqual((fx["depth"], fx["depth_limit"], fx["diff_default"]), (False, 5, True))
        self.assertEqual((symbols["XAUUSD.m"]["digits"], symbols["XAUUSD.m"]["contract"], symbols["EURUSD.m"]["tick_value"]), (2, 100.0, 0.0))


class CommandTests(SimpleTestCase):
    def run_command(self, backend="live"):
        class Svc:
            def deals_in_group(self, *a, **k):
                return [deal(1, 777000555, 0, lots=2.0), deal(2, 777000555, 1, lots=2.0)]

        @contextmanager
        def manager():
            yield Svc()

        @contextmanager
        def admin():
            api = ReadOnlyApi()
            yield mock.Mock(backend=backend, api=api)

        rows = {"rows": [{"login": 777000555, "group": "real\\B", "book": "B", "currency": "USD", "kind": "real"}]}
        out = StringIO()
        with mock.patch("clients.views_staff._mt5_users_rows", lambda: rows), mock.patch("mt5.management.commands.markup_report.get_manager_service", manager), \
                mock.patch("mt5.management.commands.markup_report.get_admin_service", admin):
            call_command("markup_report", "--from", "2023-11-01", "--to", "2023-12-31", stdout=out)
        return out.getvalue()

    def test_the_command_prints_the_labelled_memo_and_no_login(self):
        text = self.run_command()
        self.assertIn("UNVERIFIED, pending Tools for Brokers confirmation", text)
        self.assertIn("B-book: 2 deals, 4.00 lots, markup 32.00 USD (memo)", text)
        self.assertNotIn("777000555", text)

    def test_the_command_refuses_the_test_backend_and_bad_dates(self):
        with self.assertRaisesMessage(CommandError, "live MT5 server"):
            self.run_command(backend="fake")
        with self.assertRaisesMessage(CommandError, "not a date"):
            call_command("markup_report", "--from", "x", "--to", "2023-12-31")
