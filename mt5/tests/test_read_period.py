"""One read of MT5's deals gives the same numbers as the three separate reads it replaced, with one connection instead of three."""

import calendar
from datetime import date, datetime, time, timezone
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from mt5 import manager_service as ms
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.period import changes_after, figures, read_period

START, END = date(2026, 9, 1), date(2026, 9, 30)


def ts(day, hh=12):
    return calendar.timegm(datetime.combine(day, time(hh), tzinfo=timezone.utc).utctimetuple())


def deal(ticket, when, action=0, **extra):
    base = dict(ticket=ticket, time=when, action=action, entry=1, symbol="EURUSD", volume_lots=1.0, price=1.1, profit=10.0, swap=-1.0, commission=-2.0, comment="",
                market_bid=1.0999, market_ask=1.1001, digits=5, contract_size=100000.0, rate_profit=1.0, price_position=1.0990)
    return DealInfo(**{**base, **extra})


@override_settings(CRM_MT5_FAKE="1")
class ReadPeriodOnce(SimpleTestCase):
    def setUp(self):
        cache.clear()
        _FAKE_ACCOUNTS[771001] = {"name": "A", "email": "", "group": r"real\X\A", "leverage": 100, "balance": 1.0, "credit": 0.0, "deals": [
            deal(1, ts(date(2026, 8, 20))),                                          # before the first day
            deal(2, ts(date(2026, 9, 5))), deal(3, ts(date(2026, 9, 30), 23)),       # in the days, the second on the very last evening
            deal(4, ts(date(2026, 9, 30), 12), action=2, profit=500.0, swap=0.0, commission=0.0),      # a deposit
            deal(5, ts(date(2026, 10, 3))), deal(6, ts(date(2026, 10, 9)), action=3, profit=25.0),     # after the last day: a trade, a credit
            deal(7, ts(date(2026, 10, 20))),                                         # after the moment the balances were read
        ]}
        _FAKE_ACCOUNTS[771002] = {"name": "B", "email": "", "group": r"real\X\B", "leverage": 100, "balance": 1.0, "credit": 0.0,
                                  "deals": [deal(8, ts(date(2026, 9, 12)), profit=-30.0), deal(9, ts(date(2026, 10, 8)), action=2, profit=-100.0, swap=0.0, commission=0.0)]}
        self.addCleanup(_FAKE_ACCOUNTS.pop, 771001, None)
        self.addCleanup(_FAKE_ACCOUNTS.pop, 771002, None)
        self.until = ts(date(2026, 10, 15))

    def reads(self):
        """Count how many times the deals are asked from MT5."""
        calls = []
        real = ms.FakeManagerService.deals_in_group

        def counting(svc, *args, **kwargs):
            calls.append(args)
            return real(svc, *args, **kwargs)
        return calls, mock.patch.object(ms.FakeManagerService, "deals_in_group", counting)

    def test_the_numbers_are_those_of_the_three_separate_reads(self):
        separate = (figures(START, END, self.until)[0], changes_after(END, self.until)[0], changes_after(date(2026, 8, 31), self.until)[0])
        cache.clear()
        once = read_period(START, END, self.until)
        self.assertEqual(once[3], "")
        self.assertEqual(once[:3], separate)
        self.assertEqual(once[0][771001]["gross"], 20.0)          # the two trades in the days
        self.assertEqual(once[0][771001]["deposits"], 500.0)
        self.assertEqual(once[1][771001], {"balance": 7.0, "credit": 25.0})      # the 3 October trade moved the balance, the credit entry moved the credit
        self.assertEqual(once[1][771002], {"balance": -100.0, "credit": 0.0})
        self.assertEqual(once[2][771001], {"balance": 521.0, "credit": 25.0})    # everything booked from 1 September on: 3 trades of 7, the deposit

    def test_it_asks_mt5_once_and_the_single_calls_then_find_their_answers_in_the_cache(self):
        calls, patched = self.reads()
        with patched:
            read_period(START, END, self.until)
            self.assertEqual(len(calls), 1)
            figures(START, END, self.until)
            changes_after(END, self.until)
            changes_after(date(2026, 8, 31), self.until)
            read_period(START, END, self.until)
            self.assertEqual(len(calls), 1)                          # nothing was asked again
        cache.clear()
        calls, patched = self.reads()
        with patched:
            figures(START, END, self.until)
            changes_after(END, self.until)
            changes_after(date(2026, 8, 31), self.until)
            self.assertEqual(len(calls), 3)                          # the old way

    def test_a_period_that_runs_up_to_the_moment_of_reading_is_cut_there(self):
        until = ts(date(2026, 9, 20))
        separate = (figures(START, END, until)[0], changes_after(END, until)[0], changes_after(date(2026, 8, 31), until)[0])
        cache.clear()
        once = read_period(START, END, until)
        self.assertEqual(once[:3], separate)
        self.assertEqual(once[1], {})                                 # the last day has not closed yet: nothing after it

    def test_a_refused_read_gives_the_error_and_no_numbers(self):
        with mock.patch.object(ms, "_FAKE_DEALS_FAIL", True):
            self.assertIn("Could not read the deals", read_period(START, END, self.until)[3])
