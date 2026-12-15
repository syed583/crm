"""portal/tp_orders.py and manage.py check_tp_orders: TP rows by client order against MT5, and slippage per order."""

from contextlib import contextmanager
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from mt5.manager_service import DealInfo
from portal import tp_api, tp_orders as T


def tp(i, ticket, book, side, units, request, executed, typ="MarketOpen", symbol="GCZ26.b", rate=1.0, **more):
    return {"ID": str(i), "PlatformEntityID": str(ticket), "BookType": book, "Direction": side, "MtOrderType": typ, "Symbol": symbol, "Volume": units, "ContractSize": 100,
            "PlatformRequestPrice": request, "PlatformExecutionPrice": executed, "UsdPriceConversionRate": rate, "Login": "777000555", **more}


def gd(ticket, order, lots):
    return {"Deal": ticket, "Order": order, "LotVolume": lots}


def mt5(lots, price, digits=2):
    return {"lots": lots, "price": price, "digits": digits}


# order 900803: 60 percent (120 units) to the A-book at one price, 40 percent (80 units) to the B-book at another; MT5 shows one deal of 2.0 lots
ORDER = [tp(1, 579051, 2, "Sell", 120, 3000.00, 2999.50), tp(2, 579051, 1, "Sell", 80, 3000.00, 3000.00)]
GD = [gd(579051, 900803, 1.2), gd(579051, 900803, 0.8)]
DEALS = {579051: mt5(2.0, 2999.7)}                                 # (120 x 2999.5 + 80 x 3000) / 200 = 2999.7


class VolumeTests(SimpleTestCase):
    def test_the_rows_of_an_order_added_up_equal_the_one_mt5_deal(self):
        r = T.analyse(ORDER, GD, DEALS)
        self.assertEqual((r["orders"], r["volume"]["all"]["match"], r["volume"]["all"]["mismatch"]), (1, 1, 0))
        self.assertEqual(r["volume"]["per_label"]["A+B"]["match"], 1)
        self.assertEqual(r["volume"]["per_rows"]["multi"]["match"], 1)
        e = r["example"]
        self.assertEqual((e["tp_rows"], e["tickets"], round(e["tp_lots"], 6), e["mt5_lots"]), (2, 1, 2.0, 2.0))
        self.assertEqual(r["by_getdealsdata"], {"checked": 1, "match": 1})
        self.assertEqual(r["gd_rows_shared"], 1)

    def test_the_price_of_the_deal_is_the_volume_weighted_price_of_its_rows(self):
        self.assertEqual(T.analyse(ORDER, GD, DEALS)["price"], {"checked": 1, "agree": 1})
        off = T.analyse(ORDER, GD, {579051: mt5(2.0, 2999.9)})
        self.assertEqual((off["price"]["agree"], off["price_off"][0]["ticket"]), (0, 579051))

    def test_a_difference_is_listed_with_its_order_the_rows_the_sums_and_a_reason(self):
        r = T.analyse(ORDER, GD, {579051: mt5(0.8, 2999.7)})
        self.assertEqual((r["volume"]["all"]["mismatch"], r["mismatch_count"]), (1, 1))
        m = r["mismatches"][0]
        self.assertEqual((m["order"], m["rows"], round(m["tp_lots"], 6), m["mt5_lots"], m["difference"]), ("900803", 2, 2.0, 0.8, 1.2))
        self.assertIn("more than MT5", m["reason"])

    def test_a_deal_mt5_does_not_have_and_a_row_without_contract_size_are_named(self):
        r = T.analyse(ORDER + [tp(3, 111, 2, "Buy", 50, 1.0, 1.0)], GD + [gd(111, 777, 0.5)], DEALS)
        self.assertEqual((r["volume"]["all"]["match"], r["volume"]["all"]["no_mt5"]), (1, 1))
        self.assertIn("no MT5 deal", [m for m in r["mismatches"] if m["order"] == "777"][0]["reason"])
        row = dict(tp(4, 222, 2, "Buy", 50, 1.0, 1.0), ContractSize=None)
        self.assertEqual(T.analyse([row], [gd(222, 888, 0.5)], {222: mt5(0.5, 1.0)})["volume"]["all"]["no_contract"], 1)

    def test_a_single_row_order_is_counted_apart_from_a_proportional_one(self):
        r = T.analyse(ORDER + [tp(3, 222, 2, "Buy", 100, 1.0, 1.0)], GD + [gd(222, 901, 1.0)], {**DEALS, 222: mt5(1.0, 1.0)})
        self.assertEqual((r["volume"]["per_rows"]["single"]["match"], r["volume"]["per_rows"]["multi"]["match"]), (1, 1))

    def test_a_row_returned_twice_counts_once_and_a_missing_order_number_groups_by_deal(self):
        r = T.analyse(ORDER + [ORDER[0]], GD, DEALS)
        self.assertEqual((r["rows"], r["repeated"]), (2, 1))
        r = T.analyse(ORDER, [], DEALS)
        self.assertEqual((r["orders"], r["unlinked"]), (1, 1))


class SlippageTests(SimpleTestCase):
    def test_legs_stay_apart_by_book_and_the_order_total_is_their_sum(self):
        s = T.analyse(ORDER, GD, DEALS)["slippage"]
        # sell: request - executed. A leg: (3000 - 2999.5) x 120 = 60.00 worse for the client? no: the sell was filled LOWER, which is worse: +60
        self.assertEqual((s["a"]["money"], s["a"]["worse"], s["a"]["legs"]), (60.0, 1, 1))
        self.assertEqual((s["b"]["money"], s["b"]["same"], s["b"]["legs"]), (0.0, 1, 1))
        self.assertEqual((s["all"]["orders"], s["all"]["money"], s["all"]["worse"]), (1, 60.0, 1))

    def test_buy_is_execution_minus_request_and_the_usd_rate_is_applied(self):
        rows = [tp(1, 1, 2, "Buy", 100, 100.0, 100.2, rate=0.5), tp(2, 2, 2, "Buy", 100, 100.0, 99.9, rate=1.0)]
        s = T.analyse(rows, [gd(1, 10, 1.0), gd(2, 11, 1.0)], {1: mt5(1.0, 100.2), 2: mt5(1.0, 99.9)})["slippage"]
        self.assertEqual((round(s["a"]["money"], 2), s["a"]["worse"], s["a"]["better"], s["a"]["orders"]), (round(0.2 * 100 * 0.5 + (-0.1) * 100, 2), 1, 1, 2))

    def test_an_order_is_never_counted_twice_and_other_order_types_are_left_out(self):
        rows = ORDER + [ORDER[0], tp(3, 5, 2, "Buy", 100, 1.0, 1.1, typ="Limit")]
        r = T.analyse(rows, GD + [gd(5, 905, 1.0)], {**DEALS, 5: mt5(1.0, 1.1)})
        self.assertEqual((r["slippage"]["all"]["orders"], r["slippage"]["a"]["legs"], r["left_out"]), (1, 1, 1))

    def test_an_order_with_legs_in_both_books_counts_once_in_each_book_and_once_overall(self):
        r = T.analyse(ORDER, GD, DEALS)
        self.assertEqual((r["slippage"]["a"]["orders"], r["slippage"]["b"]["orders"], r["slippage"]["all"]["orders"], r["split_count"]), (1, 1, 1, 1))
        legs = r["split"][0]["legs"]
        self.assertEqual(sorted((x["book"], x["units"]) for x in legs), [("a", 120.0), ("b", 80.0)])
        self.assertEqual(r["split"][0]["total"], 60.0)

    def test_orders_are_classified_worse_better_or_the_same(self):
        rows = [tp(1, 1, 2, "Buy", 100, 100, 100.1), tp(2, 2, 2, "Buy", 100, 100, 99.9), tp(3, 3, 2, "Buy", 100, 100, 100)]
        s = T.analyse(rows, [gd(1, 10, 1), gd(2, 11, 1), gd(3, 12, 1)], {})["slippage"]
        self.assertEqual((s["a"]["worse"], s["a"]["better"], s["a"]["same"], s["all"]["orders"]), (1, 1, 1, 3))


class ReportTests(SimpleTestCase):
    def test_the_text_is_labelled_pending_and_has_no_login(self):
        text = T.render(T.analyse(ORDER, GD, DEALS), "2026-09-01", "2026-12-12")
        self.assertIn("pending Tools for Brokers confirmation", text)
        for part in ("1. Volume", "2. Slippage per order", "3. Orders split between the books", "Example order 900803", "It has 2 TP rows and 1 MT5 deal, as expected."):
            self.assertIn(part, text)
        self.assertNotIn("777000555", text)
        self.assertIn("Field names only", text)


class CommandTests(SimpleTestCase):
    def run_command(self, *extra):
        class Svc:
            def deals_in_group(self, *a, **k):
                return [DealInfo(ticket=579051, time=1_700_000_000, action=1, entry=0, symbol="GCZ26.b", volume_lots=2.0, price=2999.7, profit=0.0, swap=0.0, commission=0.0,
                                 comment="", digits=2, login=777000555)]

        @contextmanager
        def manager():
            yield Svc()

        out = StringIO()
        with override_settings(TP_PLATFORM_NAME="MT5 Live"), mock.patch.object(tp_api, "deals", lambda *a, **k: ORDER if a[1].day == 1 else []), \
                mock.patch.object(tp_api, "mt5_deals", lambda *a, **k: GD if a[1].day == 1 else []), \
                mock.patch("core.management.commands.check_tp_orders.get_manager_service", manager):
            call_command("check_tp_orders", "--from", "2026-12-01", "--to", "2026-12-01", *extra, stdout=out)
        return out.getvalue()

    def test_the_command_reports_the_example_and_no_login(self):
        text = self.run_command()
        self.assertIn("It has 2 TP rows and 1 MT5 deal, as expected.", text)
        self.assertIn("pending Tools for Brokers confirmation", text)
        self.assertNotIn("777000555", text)

    def test_bad_dates_are_refused(self):
        with self.assertRaisesMessage(CommandError, "not a date"):
            call_command("check_tp_orders", "--from", "x", "--to", "2026-12-01")
