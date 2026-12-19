"""Reading data from the trade bridge (portal/tp_api.py and manage.py fetch_tp), against a small fake bridge on this computer."""

import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from portal import tp_api
from portal.bridge import BridgeError

PASSWORD = "pretend-bridge-pass-1"
TOKEN = "pretend-token-abcdefghijklmnop"
PLATFORMS = [{"Name": "MT5 Live", "Type": 0, "IP": "10.0.0.1"}, {"Name": "FIX", "Type": 2, "IP": None}]


DEPTH_ASKED: list = []
DEPTH = {"found": [{"orderId": "5001", "platformSymbol": "EURUSD", "marketDepths": [
    {"orderEvent": None, "source": "MetaTrader5", "sourceType": "Platform", "time": "2026-12-15T10:00:00.100",
     "bids": [{"level": 1, "price": 1.08490, "volume": 1}, {"level": 0, "price": 1.08500, "volume": 1}], "asks": [{"level": 0, "price": 1.08508, "volume": 1}]},
    {"orderEvent": None, "source": "LMAX", "sourceType": "Lp", "time": "2026-12-15T10:00:00.098",
     "bids": [{"level": 0, "price": 1.08501, "volume": 1}], "asks": [{"level": 0, "price": 1.08503, "volume": 1}]}]}],
    "notFound": [{"orderId": "5002", "reason": "NoSnapshotSaved"}]}


def deal(i, direction, asked, got, **extra):
    return {"ID": str(i), "PlatformName": "MT5 Live", "Login": "100234", "Direction": direction, "Symbol": "EURUSD", "BookType": 2, "MtOrderType": "Market",
            "LPName": "LMAX", "PlatformRequestPrice": asked, "PlatformExecutionPrice": got, "BrokerProfit": 1.5, "TraderProfit": -2.0, "ExecutionMarkup": 1,
            "LPExecutionPeriod": 40, **extra}


class FakeBridge(BaseHTTPRequestHandler):
    seen: list = []
    refuse_next_token = False
    tokens_given = 0

    def log_message(self, *args):
        pass

    def _answer(self, status, body=None, raw=None):
        data = raw if raw is not None else b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append(("POST", self.path, self.headers.get("Authorization")))
        if self.path == "/api/Common/GetMarketDepthSnapshots":
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                return self._answer(401)
            DEPTH_ASKED.append(sent)
            return self._answer(200, DEPTH)
        if self.path != "/api/Auth/Login" or sent != {"username": "reader", "password": PASSWORD}:
            return self._answer(401)
        FakeBridge.tokens_given += 1
        self._answer(200, {"username": "reader", "jwt": TOKEN})

    def do_GET(self):
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.seen.append(("GET", parts.path, query, self.headers.get("Authorization")))
        if parts.path == "/api/Auth/Version":
            return self._answer(200, raw=b"15")
        if FakeBridge.refuse_next_token:
            FakeBridge.refuse_next_token = False
            return self._answer(401)
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._answer(401)
        if parts.path == "/api/Common/GetPlatforms":
            return self._answer(200, PLATFORMS)
        if parts.path == "/api/Common/GetDeals":
            first = query["From"].startswith("2026-09-01")
            return self._answer(200, [deal(1, "Buy", 1.1000, 1.1002), deal(2, "Sell", 1.1000, 1.0998)] if first else [deal(3, "Buy", 1.1000, 1.1000)])
        if parts.path == "/api/Mt5/GetDealsData":
            return self._answer(200, [{"Deal": 9001, "Order": 5001, "Action": 0, "Symbol": "EURUSD", "Price": 1.08508, "LpName": "LMAX", "BookType": 2},
                                      {"Deal": 9002, "Order": 5002, "Action": 1, "Symbol": "XAUUSD", "Price": 2650.1, "LpName": "Bbook", "BookType": 1}])
        if parts.path == "/api/Mt5/GetUsers":
            return self._answer(200, [{"login": 100234, "group": "real\\x", "country": "AE", "leverage": 100, "currency": "USD"}])
        self._answer(404)


class TpApiTests(SimpleTestCase):
    def setUp(self):
        FakeBridge.seen, FakeBridge.refuse_next_token, FakeBridge.tokens_given = [], False, 0
        DEPTH_ASKED.clear()
        tp_api.forget_token()
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeBridge)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        settings = override_settings(TP_API_URL=f"http://127.0.0.1:{server.server_address[1]}", TP_USERNAME="reader", TP_PASSWORD=PASSWORD, TP_PLATFORM_NAME="MT5 Live")
        settings.enable()
        self.addCleanup(settings.disable)

    def test_one_sign_in_serves_many_calls_and_everything_after_it_is_a_get(self):
        self.assertEqual(tp_api.version(), "15")
        self.assertEqual([p["Name"] for p in tp_api.platforms()], ["MT5 Live", "FIX"])
        self.assertEqual(tp_api.mt5_users("MT5 Live")[0]["login"], 100234)
        self.assertEqual(FakeBridge.tokens_given, 1)
        self.assertEqual([s[0] for s in FakeBridge.seen if s[0] == "POST"], ["POST"])
        self.assertEqual(FakeBridge.seen[0][:2], ("GET", "/api/Auth/Version"))                  # needs no sign-in
        self.assertIsNone(FakeBridge.seen[0][3])

    def test_a_refused_token_is_renewed_once(self):
        tp_api.platforms()
        FakeBridge.refuse_next_token = True
        self.assertEqual(len(tp_api.platforms()), 2)
        self.assertEqual(FakeBridge.tokens_given, 2)

    def test_the_deals_call_sends_the_documented_parameters_one_day_at_a_time(self):
        rows = tp_api.in_days(lambda a, b: tp_api.deals("MT5 Live", a, b), datetime(2026, 9, 1, 6, 30), datetime(2026, 9, 3, 6, 30))
        asked = [s[2] for s in FakeBridge.seen if s[1] == "/api/Common/GetDeals"]
        self.assertEqual(asked, [{"PlatformName": "MT5 Live", "From": "2026-09-01T06:30:00", "To": "2026-09-02T06:30:00", "DealType": "TRADE"},
                                 {"PlatformName": "MT5 Live", "From": "2026-09-02T06:30:00", "To": "2026-09-03T06:30:00", "DealType": "TRADE"}])
        self.assertEqual([r["ID"] for r in rows], ["1", "2", "3"])

    def test_the_figures_are_plain_counts_and_sums(self):
        figures = tp_api.summary([deal(1, "Buy", 1.1000, 1.1002), deal(2, "Sell", 1.1000, 1.0998), deal(3, "Buy", 1.1000, 1.1000), deal(4, "Sell", 1.1000, 1.1001),
                                  deal(5, "Buy", 0, 1.1)])
        self.assertEqual((figures["deals"], figures["with_both_prices"]), (5, 4))
        self.assertEqual((figures["worse_for_client"], figures["better_for_client"], figures["same_price"]), (2, 1, 1))        # buy up, sell down, flat, sell up
        self.assertEqual((figures["broker_profit"], figures["trader_profit"], figures["markup_points"], figures["avg_lp_ms"]), (7.5, -10.0, 5.0, 40.0))
        self.assertEqual(figures["book"], {"2": 5})

    def test_a_wrong_password_or_no_settings_or_http_is_refused_in_plain_words(self):
        with override_settings(TP_PASSWORD="not-it"), self.assertRaisesMessage(BridgeError, "refused the sign-in"):
            tp_api.platforms()
        with override_settings(TP_USERNAME=""), self.assertRaisesMessage(BridgeError, "TP_USERNAME"):
            tp_api.platforms()
        with override_settings(TP_API_URL="http://bridge.example.com"), self.assertRaisesMessage(BridgeError, "https"):
            tp_api.platforms()
        self.assertEqual(len([s for s in FakeBridge.seen if s[0] == "POST"]), 1)

    def test_the_command_shows_figures_and_saves_deals_but_never_the_password_or_token(self):
        with TemporaryDirectory() as folder, override_settings(BASE_DIR=Path(folder)):
            out = StringIO()
            call_command("fetch_tp", "--days", "2", "--save", stdout=out)
            text = out.getvalue()
            saved = list((Path(folder) / "logs").glob("bridge-deals-*.json"))
            self.assertEqual(len(saved), 1)
            self.assertEqual(len(json.loads(saved[0].read_text(encoding="utf-8"))), 2)        # one deal for each of the two days
        for expected in ("TP API version: 15", "Platforms: MT5 Live (MT5), FIX (FIX-API)", "LP deals: 2", "By book (1 B-book LP, 2 A-book LP): 2 2"):
            self.assertIn(expected, text)
        for secret in (PASSWORD, TOKEN):
            self.assertNotIn(secret, text)
        self.assertNotIn("100234", text)                                                      # no account login in the screen output

    def test_the_command_refuses_a_platform_the_bridge_does_not_have(self):
        with self.assertRaisesMessage(CommandError, "not a platform on the bridge"):
            call_command("fetch_tp", "--platform", "MT5 Demo", stdout=StringIO())
        with self.assertRaisesMessage(CommandError, "from 1 to 31"):
            call_command("fetch_tp", "--days", "90", stdout=StringIO())

    def test_the_depth_check_shows_both_spreads_and_why_an_order_has_none(self):
        out = StringIO()
        call_command("tp_depth_check", "--hours", "3", "--count", "4", stdout=out)
        text = out.getvalue()
        self.assertEqual(DEPTH_ASKED, [{"platformName": "MT5 Live", "orderId": ["5001", "5002"], "maxLevels": 1}])
        self.assertIn("Order 5001  EURUSD  buy  A-book LP  LP: LMAX", text)
        self.assertIn("Platform ", text)
        self.assertIn("bid 1.08500  ask 1.08508  spread 0.00008", text)                    # the best level, whatever order the levels came in
        self.assertIn("bid 1.08501  ask 1.08503  spread 0.00002   <- the LP this deal ran on", text)
        self.assertIn("Order 5002  XAUUSD  sell  B-book LP  LP: Bbook", text)
        self.assertIn("no depth saved: NoSnapshotSaved", text)
        self.assertIn("Orders with depth saved: 1 of 2. Not found: 5002 (NoSnapshotSaved)", text)
        for secret in (PASSWORD, TOKEN, "100234"):
            self.assertNotIn(secret, text)

    def test_only_the_depth_call_may_be_sent_with_post(self):
        with self.assertRaisesMessage(BridgeError, "only sends reading calls"):
            tp_api._get("/api/Configuration/KillTrade", _post={})
        self.assertEqual([s for s in FakeBridge.seen if s[0] == "POST"], [])


class SlippageFromTheBridge(SimpleTestCase):
    """Market orders only: the price done at against the price when the TP received the order. Positive = worse for the client."""

    def row(self, direction, asked, got, volume=100000, rate=1.0, book=2, kind="MarketOpen"):
        return {"BookType": book, "MtOrderType": kind, "Direction": direction, "PlatformRequestPrice": asked, "PlatformExecutionPrice": got,
                "Volume": volume, "UsdPriceConversionRate": rate}

    def test_the_lots_each_login_had_in_each_book_count_every_deal_not_only_market_orders(self):
        legs = [{**self.row("Buy", 1.1, 1.1, volume=800000, book=2), "Login": "7", "ContractSize": 100000.0, "ID": "1"},          # 8 lots to the A-book
                {**self.row("Buy", 1.1, 1.1, volume=200000, book=1), "Login": "7", "ContractSize": 100000.0, "ID": "2"},          # 2 lots stayed in the B-book
                {**self.row("Sell", 1.1, 1.1, volume=100000, book=2, kind="StopLoss"), "Login": "7", "ContractSize": 100000.0, "ID": "3"},     # not a market order: still lots
                {**self.row("Buy", 1.1, 1.1, volume=100000, book=2), "Login": "8", "ContractSize": 100000.0, "ID": "4"}]
        out = tp_api.slippage(legs)
        self.assertEqual(out["logins_lots"], {"a": {"7": 9.0, "8": 1.0}, "b": {"7": 2.0}})

    def test_a_buy_filled_higher_and_a_sell_filled_lower_are_worse_for_the_client(self):
        out = tp_api.slippage([self.row("Buy", 1.10000, 1.10002), self.row("Sell", 1.10000, 1.09998), self.row("Buy", 1.1, 1.0999), self.row("Sell", 1.1, 1.1)])
        a = out["a"]
        self.assertEqual((a["deals"], a["worse"], a["better"], a["same"]), (4, 2, 1, 1))
        self.assertAlmostEqual(a["money"], round(0.00002 * 100000 * 2 - 0.0001 * 100000, 2))         # 4.0 - 10.0
        self.assertEqual(out["b"]["deals"], 0)

    def test_the_money_of_each_login_is_kept_apart_for_each_book(self):
        """The by-group table of the All MT5 accounts page needs the A-book money and the B-book money of one login on its own."""
        rows = [{**self.row("Buy", 1.1, 1.1001), "Login": "7001"}, {**self.row("Buy", 1.1, 1.1002, book=1), "Login": "7001"}, {**self.row("Buy", 1.1, 1.1003), "Login": "7002"}]
        out = tp_api.slippage(rows)
        self.assertEqual(out["logins_book"], {"a": {"7001": 10.0, "7002": 30.0}, "b": {"7001": 20.0}})
        self.assertEqual(out["logins"], {"7001": 30.0, "7002": 30.0})              # the old per-login total is still the two books together
        self.assertAlmostEqual(sum(out["logins_book"]["a"].values()), out["a"]["money"])
        self.assertAlmostEqual(sum(out["logins_book"]["b"].values()), out["b"]["money"])

    def test_money_is_gap_times_volume_times_the_usd_rate(self):
        out = tp_api.slippage([self.row("Buy", 150.00, 150.02, volume=200000, rate=0.0066667, book=1)])
        self.assertAlmostEqual(out["b"]["money"], round(0.02 * 200000 * 0.0066667, 2))
        self.assertEqual(out["a"]["deals"], 0)

    def test_stop_limit_and_stop_out_orders_and_rows_without_both_prices_are_left_out(self):
        rows = [self.row("Buy", 1.1, 1.2, kind=k) for k in ("SL", "TP", "Stop", "Limit", "Stopout", "LimitOpen")] + [self.row("Buy", 0, 1.2), self.row("Buy", 1.1, None),
                self.row("Sell", 1.1, 1.0999, kind="MarketClose")]
        a = tp_api.slippage(rows)["a"]
        self.assertEqual((a["deals"], a["left_out"]), (1, 8))
        self.assertEqual(a["worse"], 1)

    def test_a_period_is_asked_one_day_at_a_time_kept_and_never_asked_twice(self):
        from datetime import date
        from unittest import mock
        from django.core.cache import cache
        cache.clear()
        asked = []

        def fake(platform, start, end, deal_type="TRADE"):
            asked.append(start.date())
            return [self.row("Buy", 1.1, 1.1001)]
        with mock.patch.object(tp_api, "deals", fake), mock.patch.object(tp_api, "mt5_deals", lambda *a, **k: []):
            out = tp_api.period_slippage("MT5 Live", date(2026, 9, 1), date(2026, 9, 3))
            self.assertEqual((out["a"]["deals"], out["a"]["worse"], out["left"], out["days"]), (3, 3, 0, 3))
            again = tp_api.period_slippage("MT5 Live", date(2026, 9, 2), date(2026, 9, 3))
            self.assertEqual(again["a"]["deals"], 2)
        self.assertEqual(asked, [date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3)])           # 2 and 3 came from the keep the second time

    def test_when_the_time_is_used_up_the_rest_is_left_for_the_next_ask(self):
        from datetime import date
        from unittest import mock
        from django.core.cache import cache
        cache.clear()
        with mock.patch.object(tp_api, "deals", lambda *a, **k: [self.row("Sell", 1.1, 1.1)]), mock.patch.object(tp_api, "mt5_deals", lambda *a, **k: []):
            first = tp_api.period_slippage("MT5 Live", date(2026, 9, 1), date(2026, 9, 5), budget_seconds=-1)
            self.assertEqual(first["left"] + first["days"], 5)
            self.assertGreater(first["left"], 0)
            full = tp_api.period_slippage("MT5 Live", date(2026, 9, 1), date(2026, 9, 5), budget_seconds=60)
            self.assertEqual((full["left"], full["a"]["deals"]), (0, 5))


class CrossCheckTests(SimpleTestCase):
    """portal/tp_check.py: TP rows against MT5 rows of the same deals."""

    def tp(self, i, direction="Buy", ask=1.1000, got=1.1002, **more):
        return {"ID": str(i), "PlatformEntityID": str(9000 + i), "Direction": direction, "Symbol": "EURUSD", "BookType": 2, "MtOrderType": "MarketOpen", "Volume": 100000, "ContractSize": 100000,
                "PlatformRequestPrice": ask, "PlatformExecutionPrice": got, "UsdPriceConversionRate": 1.0, "TraderProfit": 5.0, "Time": "2026-12-10T10:00:00", **more}

    def mt5(self, i, price=1.1002, lots=1.0, profit=5.0, action=0, **more):
        return {"Deal": 9000 + i, "Action": action, "Price": price, "LotVolume": lots, "Profit": profit, "Storage": -0.5, "Commission": -3.0, "Digits": 5, "Time": "2026-12-10T10:00:00", **more}

    def test_everything_agrees_when_the_two_records_are_the_same(self):
        from portal.tp_check import cross_check
        r = cross_check([self.tp(1), self.tp(2, "Sell", 1.1000, 1.0999)], [self.mt5(1), self.mt5(2, price=1.0999, action=1)])
        self.assertEqual((r["matched"], r["tp_unmatched"], r["mt5_unmatched"]), (2, 0, 0))
        self.assertEqual((r["price_different"], r["side_different"], r["size_different"], r["profit_different"]), (0, 0, 0, 0))
        self.assertEqual(r["slippage"]["a"]["money"], round(0.0002 * 100000 + 0.0001 * 100000, 2))        # buy filled higher, sell filled lower: both worse
        self.assertEqual(r["slippage_by_tp"]["a"]["money"], r["slippage"]["a"]["money"])
        self.assertEqual(r["clock_hours"], 0.0)
        self.assertEqual(r["books"]["a"]["deals"], 2)
        self.assertEqual(r["tp_rows_sharing_a_deal"], 0)
        self.assertEqual(len(r["biggest_slippage"]), 2)

    def test_a_wrong_price_size_side_or_profit_is_found_and_shown(self):
        from portal.tp_check import cross_check
        r = cross_check([self.tp(1), self.tp(2)], [self.mt5(1, price=1.1010, profit=9.0, lots=2.0), self.mt5(2, action=1)])
        self.assertEqual((r["price_different"], r["size_different"], r["profit_different"], r["side_different"]), (1, 1, 1, 1))
        self.assertEqual(r["price_examples"][0]["mt5_price"], 1.101)
        self.assertEqual(r["profit_examples"][0]["mt5_profit"], 9.0)

    def test_unmatched_deals_on_either_side_are_counted(self):
        from portal.tp_check import cross_check
        r = cross_check([self.tp(1), self.tp(2)], [self.mt5(1), self.mt5(7)])
        self.assertEqual((r["matched"], r["tp_unmatched"], r["mt5_unmatched"]), (1, 1, 1))

    def test_a_dollar_pair_with_a_rate_that_is_not_one_is_named(self):
        from portal.tp_check import cross_check
        r = cross_check([self.tp(1, UsdPriceConversionRate=0.5)], [self.mt5(1)])
        self.assertEqual(r["rate_odd"], [{"symbol": "EURUSD", "rate": 0.5}])

    def test_the_command_prints_plain_lines_and_never_a_login(self):
        from django.core.management import call_command
        from io import StringIO
        from unittest import mock
        tp_rows = [self.tp(1, Login="777000111")]
        out = StringIO()
        with mock.patch.object(tp_api, "deals", lambda *a, **k: tp_rows), mock.patch.object(tp_api, "mt5_deals", lambda *a, **k: [self.mt5(1)]), \
                override_settings(TP_PLATFORM_NAME="MT5 Live"):
            call_command("check_tp_figures", "--from", "2026-12-10", "--to", "2026-12-10", stdout=out)
        text = out.getvalue()
        for line in ("matched on the MT5 deal number 1", "Price: the TP's executed price equals MT5's deal price on 1 of 1", "A-book: 20.00", "Nothing was changed."):
            self.assertIn(line, text)
        self.assertNotIn("777000111", text)
        self.assertNotIn(PASSWORD, text)


class SlippagePerClientOrder(SimpleTestCase):
    """The legs (TP rows) of one client order are added up per order and per book, each leg on its own price and volume. MT5's price and lots are not used."""

    def tp(self, i, entity, volume, got=1.1002, book=2, login="7001", **more):
        return {"ID": str(i), "PlatformEntityID": str(entity), "Direction": "Buy", "Symbol": "EURUSD", "BookType": book, "MtOrderType": "MarketOpen", "Volume": volume,
                "ContractSize": 100000, "PlatformRequestPrice": 1.1000, "PlatformExecutionPrice": got, "UsdPriceConversionRate": 1.0, "Login": login, **more}

    MT5 = [{"Deal": 9001, "Order": 5001, "LotVolume": 0.4}, {"Deal": 9001, "Order": 5001, "LotVolume": 0.6}]       # GetDealsData: one row for each LP leg of the deal

    def test_two_legs_of_one_order_are_one_order_and_each_leg_keeps_its_own_price(self):
        legs = [self.tp(1, 9001, 40000, got=1.1001), self.tp(2, 9001, 60000, got=1.1003)]
        out = tp_api.slippage(legs, self.MT5)
        a = out["a"]
        self.assertEqual((a["deals"], a["legs"]), (1, 2))
        self.assertAlmostEqual(a["money"], 0.0001 * 40000 + 0.0003 * 60000)                    # 4.00 + 18.00, not MT5's price on the whole lot
        self.assertEqual(out["orders"][0]["order"], "5001")
        self.assertEqual((out["orders"][0]["lots"], out["orders"][0]["mt5_lots"], out["orders"][0]["lots_ok"]), (1.0, 1.0, True))

    def test_an_order_that_went_to_both_books_is_one_order_in_each_book_with_its_own_money(self):
        legs = [self.tp(1, 9001, 60000, got=1.1002, book=2), self.tp(2, 9001, 40000, got=1.1005, book=1)]
        out = tp_api.slippage(legs, self.MT5)
        self.assertEqual((out["a"]["deals"], out["b"]["deals"]), (1, 1))
        self.assertAlmostEqual(out["a"]["money"], 0.0002 * 60000)
        self.assertAlmostEqual(out["b"]["money"], 0.0005 * 40000)
        self.assertEqual(out["check"], {"orders": 1, "no_mt5": 0, "lots_differ": 0})        # the lots check is for the whole order, once

    def test_a_tp_row_listed_twice_counts_once_by_its_id(self):
        out = tp_api.slippage([self.tp(1, 9001, 50000), self.tp(1, 9001, 50000)], self.MT5)
        self.assertEqual(out["a"]["legs"], 1)
        self.assertAlmostEqual(out["a"]["money"], 0.0002 * 50000)

    def test_lots_of_the_legs_against_mt5_within_0_0001(self):
        out = tp_api.slippage([self.tp(1, 9001, 40000), self.tp(2, 9001, 60000)], [{"Deal": 9001, "Order": 5001, "LotVolume": 1.00005}])
        self.assertEqual(out["check"]["lots_differ"], 0)                                     # 0.00005 is inside the tolerance
        out = tp_api.slippage([self.tp(1, 9001, 40000), self.tp(2, 9001, 60000)], [{"Deal": 9001, "Order": 5001, "LotVolume": 1.5}])
        self.assertEqual(out["check"]["lots_differ"], 1)
        self.assertFalse(out["orders"][0]["lots_ok"])

    def test_a_deal_mt5_does_not_have_is_its_own_order_and_is_counted_in_no_mt5(self):
        out = tp_api.slippage([self.tp(1, 777, 100000)], [])
        self.assertEqual((out["a"]["deals"], out["check"]["no_mt5"]), (1, 1))
        self.assertIsNone(out["orders"][0]["mt5_lots"])

    def test_symbols_and_accounts_are_kept_for_the_drill_down(self):
        legs = [self.tp(1, 9001, 100000, got=1.1002), self.tp(2, 9002, 100000, got=1.1004, login="7002", Symbol="GBPUSD")]
        out = tp_api.slippage(legs, self.MT5)
        self.assertEqual(out["symbols"]["a"]["EURUSD"], {"orders": 1, "lots": 1.0, "money": 20.0})
        self.assertEqual(out["symbols"]["a"]["GBPUSD"]["money"], 40.0)
        self.assertEqual(out["logins_book"]["a"], {"7001": 20.0, "7002": 40.0})

    def test_the_detail_has_one_entry_for_each_leg(self):
        detail = []
        tp_api.slippage([self.tp(1, 9001, 40000), self.tp(2, 9001, 60000)], self.MT5, detail)
        self.assertEqual([(d["tp"], d["order"], d["volume"]) for d in detail], [("1", "5001", 40000.0), ("2", "5001", 60000.0)])
