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
        if parts.path == "/api/Mt5/GetUsers":
            return self._answer(200, [{"login": 100234, "group": "real\\x", "country": "AE", "leverage": 100, "currency": "USD"}])
        self._answer(404)


class TpApiTests(SimpleTestCase):
    def setUp(self):
        FakeBridge.seen, FakeBridge.refuse_next_token, FakeBridge.tokens_given = [], False, 0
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
