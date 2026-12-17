"""check_swap_commission adds swap and commission up per book, per kind of account and per server day, from MT5's deals (read only)."""

import calendar
from datetime import date, datetime, time, timezone
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings

from mt5.management.commands.check_swap_commission import analyse
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo, PositionInfo

MON, TUE, WED = date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16)


def ts(day, hh=12, mm=0):
    return calendar.timegm(datetime.combine(day, time(hh, mm), tzinfo=timezone.utc).utctimetuple())


def deal(ticket, login, when, action=0, **extra):
    base = dict(ticket=ticket, time=when, action=action, entry=1, symbol="EURUSD", volume_lots=1.0, price=1.1, profit=10.0, swap=-1.0, commission=-2.0,
                comment="", login=login)
    return DealInfo(**{**base, **extra})


def acct(login, book, currency="USD", kind="real", registration=None):
    return {"login": login, "group": f"real\\{book}", "book": book, "currency": currency, "kind": kind, "registration": registration}


ROWS = [acct(1, "A"), acct(2, "B"), acct(3, "A", currency="EUR"), acct(4, "A", kind="demo"), acct(5, ""),
        acct(6, "A", registration=datetime(2026, 12, 20, tzinfo=timezone.utc))]
DEALS = [
    deal(1, 1, ts(MON), swap=-3.0, commission=-1.0, volume_lots=2.0),                              # A-book, Monday
    deal(2, 1, ts(WED, 23, 59), swap=-9.0, commission=-4.0),                                       # A-book, last minute of Wednesday: counted
    deal(3, 1, ts(date(2026, 12, 17), 0, 0), swap=-100.0),                                          # Thursday 00:00: after the days
    deal(4, 2, ts(TUE), swap=-5.0, commission=-0.075, fee=-0.5),                                   # B-book
    deal(5, 3, ts(TUE), swap=-7.0),                                                                  # other currency
    deal(6, 4, ts(TUE), swap=-11.0),                                                                 # demo
    deal(7, 5, ts(TUE), swap=-2.0, commission=-1.0, price_gateway=1.1),                            # mixed: provider price, so A-book
    deal(8, 5, ts(TUE), swap=-4.0, commission=-1.0),                                               # mixed: no provider price, so B-book
    deal(9, 6, ts(TUE), swap=-13.0),                                                                 # opened after the last day
    deal(10, 99, ts(TUE), swap=-17.0),                                                               # an account that is not on the server any more
    deal(11, 1, ts(TUE), action=7, profit=-6.0, swap=0.0, commission=0.0),                         # a commission charge booked as its own entry
    deal(12, 1, ts(TUE), action=2, profit=500.0, swap=0.0, commission=0.0),                        # a deposit: not a trade, not "other"
]
POSITIONS = [PositionInfo(ticket=1, symbol="EURUSD", side="buy", volume_lots=1.0, price_open=1.1, price_current=1.1, profit=0.0, swap=-1.5, opened_at=ts(WED), login=1)]


class Analyse(SimpleTestCase):
    def setUp(self):
        self.res = analyse(ROWS, DEALS, POSITIONS, MON, WED)

    def test_the_sheet_figures_are_the_usd_real_accounts_opened_by_the_last_day(self):
        a, b = self.res["classes"]["counted"]["A"], self.res["classes"]["counted"]["B"]
        self.assertEqual((a["swap"], a["commission"], a["lots"]), (-3.0 - 9.0 - 2.0, -1.0 - 4.0 - 1.0, 4.0))      # Thursday 00:00 is not in
        self.assertEqual((b["swap"], b["fees"], round(b["commission"], 2)), (-5.0 - 4.0, -0.5, round(-0.07 - 1.0, 2)))

    def test_what_the_sheet_leaves_out_is_shown_apart(self):
        c = self.res["classes"]
        self.assertEqual(c["other currency"]["A"]["swap"], -7.0)
        self.assertEqual(c["demo"]["A"]["swap"], -11.0)
        self.assertEqual(c["opened after the last day"]["A"]["swap"], -13.0)
        self.assertEqual(c["not on the server list now"]["B"]["swap"], -17.0)

    def test_the_days_are_server_days_and_the_last_minute_of_wednesday_is_in(self):
        self.assertEqual(self.res["days"][WED]["A"]["swap"], -9.0)
        self.assertEqual(self.res["days"][MON]["A"]["swap"], -3.0)

    def test_a_commission_charge_is_listed_as_other_and_open_swap_apart(self):
        self.assertEqual(self.res["other"][("counted", 7)]["profit"], -6.0)
        self.assertNotIn(("counted", 2), self.res["other"])
        self.assertEqual(self.res["open"][("counted", "A")], {"positions": 1, "swap": -1.5})


@override_settings(CRM_MT5_FAKE="1")
class Printout(TestCase):
    def test_the_command_runs_on_the_fake_server_and_prints_every_section(self):
        cache.clear()
        _FAKE_ACCOUNTS[772001] = {"name": "A", "email": "", "group": r"real\X\A", "leverage": 100, "balance": 1.0, "credit": 0.0,
                                  "deals": [deal(1, 772001, ts(TUE), swap=-3.0)]}
        self.addCleanup(_FAKE_ACCOUNTS.pop, 772001, None)
        out = StringIO()
        call_command("check_swap_commission", "--from", "2026-12-14", "--to", "2026-12-16", stdout=out)
        text = out.getvalue()
        for part in ("1. SHEET FIGURES", "2. LEFT OUT", "3. BY SERVER DAY", "4. ENTRIES", "5. WHERE MT5 BOOKS", "6. SWAP ON POSITIONS"):
            self.assertIn(part, text)
