"""The bridge connection: one sign-in, then reading only, against a small fake bridge on this computer."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog
from clients.tests import make_owner
from core.models import ensure_roles
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from portal import bridge

PASSWORD = "pretend-bridge-pass-1"
TOKEN = "pretend-token-abcdefghijklmnop"
PLATFORMS = [{"Name": "MT5 Live", "Type": 0, "IP": "10.0.0.1"}, {"Name": "MT4 Live", "Type": 1, "IP": None}]
SPEC = {"paths": {"/api/positions": {"get": {"parameters": [{"name": "platform"}]}}, "/api/orders": {"post": {}}}}


class FakeBridge(BaseHTTPRequestHandler):
    seen: list = []
    give_spec = True
    move_login_to = ""

    def log_message(self, *args):
        pass

    def _answer(self, status, body=None, headers=()):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append(("POST", self.path, self.headers.get("Authorization")))
        if self.move_login_to:
            return self._answer(307, headers=[("Location", self.move_login_to)])
        if self.path != "/api/Auth/Login" or sent != {"username": "reader", "password": PASSWORD}:
            return self._answer(401)
        self._answer(200, {"username": "reader", "jwt": TOKEN})

    def do_GET(self):
        self.seen.append(("GET", self.path, self.headers.get("Authorization")))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._answer(401)
        if self.path == "/swagger/v1/swagger.json":
            return self._answer(200, SPEC) if self.give_spec else self._answer(404)
        if self.path == "/api/Common/GetPlatforms":
            return self._answer(200, PLATFORMS)
        self._answer(404)


@override_settings(CRM_MT5_FAKE="1")
class BridgeTests(TestCase):
    def setUp(self):
        cache.clear()
        FakeBridge.seen, FakeBridge.give_spec, FakeBridge.move_login_to = [], True, ""
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeBridge)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        settings = override_settings(TP_API_URL=self.url, TP_USERNAME="reader", TP_PASSWORD=PASSWORD, TP_PLATFORM_NAME="MT5 Live")
        settings.enable()
        self.addCleanup(settings.disable)

    def test_signs_in_once_and_after_that_only_reads(self):
        result = bridge.check()
        self.assertTrue(result["signed_in"], result["message"])
        self.assertEqual([s for s in FakeBridge.seen if s[0] != "GET"], [("POST", "/api/Auth/Login", None)])
        self.assertEqual(result["calls"], ["GET /api/positions  (platform)", "POST /api/orders"])
        self.assertEqual(result["found"], ["GET /api/Common/GetPlatforms -> 200"])        # an address the bridge does not have is left out
        self.assertEqual(result["platforms"], ["MT5 Live (MT5)", "MT4 Live (MT4)"])
        text = bridge.report_text(result)
        self.assertIn("Fields in the sign-in reply: username, jwt", text)
        self.assertIn("Platforms on the bridge: MT5 Live (MT5), MT4 Live (MT4)", text)
        self.assertNotIn("Problem", text)
        for secret in (PASSWORD, TOKEN):
            self.assertNotIn(secret, text)

    def test_a_wrong_password_is_tried_once_and_nothing_else_is_asked(self):
        with override_settings(TP_PASSWORD="not-it"):
            result = bridge.check()
        self.assertFalse(result["signed_in"])
        self.assertIn("refused the sign-in", result["message"])
        self.assertEqual(len(FakeBridge.seen), 1)

    def test_the_password_is_not_sent_without_https_or_to_another_address(self):
        with override_settings(TP_API_URL="http://bridge.example.com"):
            self.assertIn("https", bridge.check()["message"])
        self.assertEqual(FakeBridge.seen, [])
        FakeBridge.move_login_to = self.url + "/elsewhere"                          # the bridge tries to send the sign-in somewhere else
        result = bridge.check()
        self.assertIn("HTTP 307", result["message"])
        self.assertEqual([s[1] for s in FakeBridge.seen], ["/api/Auth/Login"])

    def test_a_platform_name_the_bridge_does_not_have_is_called_out(self):
        with override_settings(TP_PLATFORM_NAME="MT5 Demo"):
            self.assertIn("TP_PLATFORM_NAME is 'MT5 Demo'", bridge.report_text(bridge.check()))

    def test_without_settings_nothing_is_sent(self):
        with override_settings(TP_PASSWORD=""):
            self.assertIn("TP_PASSWORD", bridge.check()["message"])
        self.assertEqual(FakeBridge.seen, [])

    def test_the_command_saves_the_report_and_the_list_of_calls(self):
        with TemporaryDirectory() as folder, override_settings(BASE_DIR=Path(folder)):
            out = StringIO()
            call_command("check_bridge", stdout=out)
            saved = (Path(folder) / "logs" / "bridge-check.txt").read_text(encoding="utf-8")
            self.assertIn("Signed in: yes", saved)
            self.assertEqual(json.loads((Path(folder) / "logs" / "bridge-api.json").read_text(encoding="utf-8")), SPEC)
            for secret in (PASSWORD, TOKEN):
                self.assertNotIn(secret, saved + out.getvalue())

    def test_the_page_asks_the_bridge_only_when_the_button_is_pressed(self):
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        page = self.client.get(reverse("bridge_status"))
        self.assertContains(page, "Check connection")
        self.assertNotContains(page, PASSWORD)
        self.assertEqual(FakeBridge.seen, [])
        done = self.client.post(reverse("bridge_status"))
        self.assertContains(done, "Connected.")
        self.assertNotContains(done, TOKEN)
        self.assertEqual(AuditLog.objects.filter(action="bridge_checked").count(), 1)
        sent = len(FakeBridge.seen)
        self.assertContains(self.client.post(reverse("bridge_status")), "A check ran a moment ago")       # pressed again at once
        self.assertEqual(len(FakeBridge.seen), sent)

    def test_the_a_book_share_comes_from_the_deals_that_carry_an_lp_price(self):
        now = int(time.time()) - 600

        def deal(ticket, symbol, lots, gateway, **extra):
            return DealInfo(ticket=ticket, time=now, action=0, entry=0, symbol=symbol, volume_lots=lots, price=1.1002, profit=0.0, comment="",
                            market_bid=1.1000, market_ask=1.1002, price_gateway=gateway, digits=5, contract_size=100000.0, rate_profit=1.0, **extra)

        def closing():       # MT5 booked exactly price moved x contract x lots, so the money formula is trusted
            return DealInfo(ticket=9, time=now, action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=1.1010, profit=100.0, swap=-2.0, commission=-3.0,
                            comment="", market_bid=1.1010, market_ask=1.1012, price_gateway=1.1011, digits=5, contract_size=100000.0, rate_profit=1.0,
                            price_position=1.1000)

        _FAKE_ACCOUNTS[882001] = {"name": "A", "email": "", "group": r"real\X\AA-A", "leverage": 100, "balance": 10.0, "credit": 0.0,
                                  "deals": [deal(1, "EURUSD", 2.0, 1.1001, commission=-7.0, swap=0.0), closing(), deal(2, "XAUUSD", 1.0, 0.0, commission=0.0, swap=0.0)]}
        self.addCleanup(_FAKE_ACCOUNTS.pop, 882001, None)
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        page = self.client.get(reverse("bridge_status"))
        f = page.context["figures"]
        self.assertEqual((f["a"]["lots"], f["b"]["lots"], f["a_pct"], f["b_pct"]), (3.0, 1.0, 75.0, 25.0))
        self.assertEqual((f["a"]["commission"], f["a"]["swap"]), (-10.0, -2.0))
        self.assertTrue(f["money_trusted"])
        self.assertEqual(round(f["a"]["kept"], 2), 30.0)          # 2 lots 1 point above the LP's price, and 1 lot sold 1 point under it
        self.assertEqual({s["symbol"]: s["a_pct"] for s in f["symbols"]}, {"EURUSD": 100.0, "XAUUSD": 0.0})
        self.assertContains(page, "75.0%")
        self.assertEqual(FakeBridge.seen, [])                     # these figures come from MT5: the bridge is not asked

    def test_group_by_group_adds_up_to_the_totals_and_gives_each_group_its_share(self):
        from mt5.abook import split

        def deal(login, lots, gateway, profit=0.0):
            return DealInfo(ticket=1, login=login, time=0, action=0, entry=0, symbol="EURUSD", volume_lots=lots, price=1.1, profit=profit, swap=-1.0,
                            commission=-2.0, comment="", price_gateway=gateway)

        deals = [deal(1, 3.0, 1.1, 10.0), deal(2, 1.0, 0.0, -4.0), deal(3, 2.0, 1.1, 5.0), deal(3, 2.0, 0.0, 7.0)]
        out = split(deals, {1, 2, 3}, {1: "A", 2: "B", 3: "mixed"}, {1: r"real\X\AA-A", 2: r"real\X\BB-B", 3: r"real\X\MM-M"})
        groups = {g["group"]: g for g in out["groups"]}
        self.assertEqual({k: (g["a"]["lots"], g["b"]["lots"], g["a_pct"]) for k, g in groups.items()},
                         {r"real\X\AA-A": (3.0, 0.0, 100.0), r"real\X\BB-B": (0.0, 1.0, 0.0), r"real\X\MM-M": (2.0, 2.0, 50.0)})
        self.assertEqual(groups[r"real\X\MM-M"]["b_pct"], 50.0)
        for side in ("a", "b"):
            for key in ("lots", "gross", "commission", "swap", "deals"):
                self.assertAlmostEqual(sum(g[side][key] for g in out["groups"]), out[side][key], places=6, msg=(side, key))
        self.assertEqual([g["group"] for g in out["groups"]], [r"real\X\MM-M", r"real\X\AA-A", r"real\X\BB-B"])        # the busiest group first (4, 3 and 1 lots)

    def test_the_bridge_page_shows_the_group_table_with_a_total_line(self):
        now = int(time.time()) - 600
        for login, group, gateway in ((882011, r"real\X\AA-A", 1.1001), (882012, r"real\X\BB-B", 0.0)):
            _FAKE_ACCOUNTS[login] = {"name": "N", "email": "", "group": group, "leverage": 100, "balance": 10.0, "credit": 0.0,
                                     "deals": [DealInfo(ticket=login, time=now, action=0, entry=0, symbol="EURUSD", volume_lots=2.0, price=1.1002, profit=0.0, comment="",
                                                        price_gateway=gateway, swap=0.0, commission=-1.0)]}
            self.addCleanup(_FAKE_ACCOUNTS.pop, login, None)
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        page = self.client.get(reverse("bridge_status"))
        self.assertContains(page, "Group by group")
        self.assertContains(page, 'id="bridge-groups"')
        self.assertContains(page, 'id="bridge-groups-total"')
        names = [g["group"] for g in page.context["figures"]["groups"]]
        self.assertIn(r"real\X\AA-A", names)
        self.assertIn(r"real\X\BB-B", names)

    def test_a_group_mapped_a_or_b_book_counts_as_mapped(self):
        from mt5.abook import split

        def deal(login, gateway):
            return DealInfo(ticket=1, login=login, time=0, action=0, entry=0, symbol="EURUSD", volume_lots=1.0, price=1.1, profit=0.0, swap=0.0,
                            commission=0.0, comment="", price_gateway=gateway)

        out = split([deal(1, 1.1), deal(2, 0.0), deal(3, 1.1), deal(3, 0.0)], {1, 2, 3}, {1: "B", 2: "A", 3: "mixed"})
        self.assertEqual((out["a"]["lots"], out["b"]["lots"], out["a_without_price"]), (2.0, 2.0, 1.0))
        self.assertFalse(out["unknown"])

    def test_no_lp_price_at_all_says_so_instead_of_showing_zero_percent(self):
        _FAKE_ACCOUNTS[882002] = {"name": "B", "email": "", "group": r"real\X\BB-B", "leverage": 100, "balance": 10.0, "credit": 0.0,
                                  "deals": [DealInfo(ticket=1, time=int(time.time()) - 600, action=0, entry=0, symbol="EURUSD", volume_lots=1.0, price=1.1,
                                                     profit=0.0, swap=0.0, commission=0.0, comment="")]}
        self.addCleanup(_FAKE_ACCOUNTS.pop, 882002, None)
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        page = self.client.get(reverse("bridge_status"))
        self.assertContains(page, "recorded no liquidity provider price")
        self.assertNotContains(page, "A-book share")

    def test_only_money_staff_reach_the_page(self):
        ensure_roles()
        sales = get_user_model().objects.create_user("sales", password="s" * 12, is_staff=True)
        sales.groups.add(Group.objects.get(name="Sales"))
        self.client.force_login(sales)
        self.assertIn(self.client.post(reverse("bridge_status")).status_code, (302, 403))
        self.assertEqual(FakeBridge.seen, [])
