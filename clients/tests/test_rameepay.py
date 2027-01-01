"""RameePay V2: the signed and encrypted envelope follows RameePay's own reference, and every call is checked before it is sent. No network is used."""

import base64
import json
import os
from unittest import mock

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.test import SimpleTestCase

from clients import rameepay as rp

ENC = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"       # made-up test keys, not real ones
SIG = "ffeeddccbbaa99887766554433221100ffeeddccbbaa99887766554433221100"
ENV = {"RAMEEPAY_AGENT_CODE": "TESTAGENT1234", "RAMEEPAY_ENCRYPTION_KEY": ENC, "RAMEEPAY_SIGNING_KEY": SIG}

# Made by RameePay's own Node.js reference helper (from the seller portal's API docs) with the test keys above.
NODE = {"payload": "iev353R3Xzl/oOyDdOeWS/zI+ceUA17MiinyCm6KqjJEHc8GYJcg6TOieMCkGikZRItt0Z/0eAHSeM7XlZfRmpCFTbauFpqCgg==",
        "ts": "1798800000000", "nonce": "0123456789abcdef0123456789abcdef",
        "sig": "6b9fb9bca59771c8c1da4d7bfdddbd66a7884524db21ac091ffe32164afe34cc",
        "wsig": "be379571248e2550fc6aaa2ba1aab695a642a6ceda2a2892ad07ae41f1794c9a"}


class RameePayTests(SimpleTestCase):
    def test_we_read_what_rameepays_own_code_encrypted_and_sign_exactly_like_it(self):
        self.assertEqual(rp.decode(ENC, NODE["payload"]), {"amount": 499, "orderid": "ORD1001", "note": "x"})
        self.assertEqual(rp.sign(SIG, "/order/generate", "TESTAGENT1234", NODE["ts"], NODE["nonce"], NODE["payload"]), NODE["sig"])
        self.assertTrue(rp.verify_webhook(SIG, "TESTAGENT1234", NODE["ts"], NODE["nonce"], NODE["payload"], NODE["wsig"]))
        self.assertFalse(rp.verify_webhook(SIG, "TESTAGENT1234", NODE["ts"], NODE["nonce"], NODE["payload"] + "A", NODE["wsig"]))
        self.assertFalse(rp.verify_webhook(SIG, "OTHERAGENT999", NODE["ts"], NODE["nonce"], NODE["payload"], NODE["wsig"]))

    def test_the_layout_is_iv_then_tag_then_ciphertext_and_round_trips(self):
        iv = b"\x01" * 12
        encryptor = Cipher(algorithms.AES(bytes.fromhex(ENC)), modes.GCM(iv)).encryptor()
        ct = encryptor.update(b'{"a":1}') + encryptor.finalize()
        self.assertEqual(rp.decode(ENC, base64.b64encode(iv + encryptor.tag + ct).decode()), {"a": 1})
        sent = rp.encode(ENC, {"amount": 5, "orderid": "ORD1"})
        self.assertEqual(len(base64.b64decode(sent)), 12 + 16 + len(json.dumps({"amount": 5, "orderid": "ORD1"}, separators=(",", ":"))))
        self.assertNotEqual(rp.encode(ENC, {"a": 1}), rp.encode(ENC, {"a": 1}))   # a fresh IV every call
        with self.assertRaises(rp.RameePayError):
            rp.decode("ab" * 32, sent)                                              # a wrong key is refused, not guessed

    def env(self):
        return mock.patch.dict(os.environ, ENV)

    def fake(self, result=None, plain=None):
        seen = {}

        def post(url, body, headers=None):
            seen.update(url=url, body=body, headers=headers)
            return plain if plain is not None else {"success": True, "payload": rp.encode(ENC, result if result is not None else {})}
        return seen, post

    def test_a_call_is_signed_encrypted_and_the_amount_never_travels_in_the_clear(self):
        seen, post = self.fake({"success": True, "statusCode": 1000, "url": "https://pay.example/x", "orderid": "R1", "merchantid": "ORD12345"})
        with self.env():
            out = rp.generate_order(499, "ORD12345", rurl="https://crm.example/back", note="Deposit", post=post)
        self.assertEqual(out["url"], "https://pay.example/x")
        self.assertEqual(seen["url"], "https://apis.rameepay.io/v2/order/generate")
        self.assertEqual(sorted(seen["body"]), ["payload"])
        self.assertNotIn("499", json.dumps(seen["body"]))
        self.assertEqual(rp.decode(ENC, seen["body"]["payload"]), {"amount": 499.0, "orderid": "ORD12345", "rurl": "https://crm.example/back", "note": "Deposit"})
        h = seen["headers"]
        self.assertEqual(sorted(h), ["x-agent-code", "x-nonce", "x-signature", "x-timestamp"])
        self.assertEqual(h["x-agent-code"], "TESTAGENT1234")
        self.assertRegex(h["x-timestamp"], r"^\d{13}$")                             # milliseconds
        self.assertRegex(h["x-nonce"], r"^[A-Za-z0-9]{8,64}$")
        self.assertEqual(h["x-signature"], rp.sign(SIG, "/order/generate", "TESTAGENT1234", h["x-timestamp"], h["x-nonce"], seen["body"]["payload"]))
        self.assertNotIn(ENC, json.dumps(seen)), self.assertNotIn(SIG, json.dumps(seen))    # no key is ever sent

    def test_every_call_has_its_own_nonce(self):
        seen, post = self.fake({"success": True, "statusCode": 1000})
        nonces = set()
        with self.env():
            for _ in range(5):
                rp.balance(post=post)
                nonces.add(seen["headers"]["x-nonce"])
        self.assertEqual(len(nonces), 5)

    def test_balance_sends_an_empty_encrypted_object_and_reads_the_answer(self):
        seen, post = self.fake({"success": True, "statusCode": 1000, "payout_balance": 10, "unsettle_balance": 0, "settle_balance": 5})
        with self.env():
            self.assertEqual(rp.balance(post=post)["payout_balance"], 10)
        self.assertEqual(rp.decode(ENC, seen["body"]["payload"]), {})
        self.assertEqual(seen["url"], "https://apis.rameepay.io/v2/balance")

    def test_refusals_are_raised_with_the_status_code_and_plain_errors_too(self):
        _, post = self.fake({"success": False, "statusCode": 1505, "message": "not enough balance"})
        with self.env(), self.assertRaises(rp.RameePayError) as e:
            rp.withdraw_to_account(name="A B", mobile="9876543210", account="123", ifsc="HDFC0000123", amount=5, orderid="PO1", post=post)
        self.assertEqual((str(e.exception), e.exception.code), ("not enough balance", 1505))
        for code, words in ((1101, "did not accept the agent code"), (1102, "clock"), (1103, "IP not allowed"), (1106, "Encryption Key"), (1107, "inactive")):
            _, plain = self.fake(plain={"success": False, "statusCode": code, "message": "Unauthorized."})
            with self.env(), self.assertRaises(rp.RameePayError) as e:
                rp.balance(post=plain)
            self.assertIn(words, str(e.exception))
            self.assertEqual(e.exception.code, code)
        _, wrong = self.fake({"success": True, "statusCode": 1302, "message": "Invalid Order Id"})    # a code other than 1000 is a refusal even when success says true
        with self.env(), self.assertRaises(rp.RameePayError):
            rp.order_status("ORD12345", post=wrong)
        _, ok = self.fake({"success": True, "statusCode": 1000, "orderid": "R1", "status": "SUCCESS", "amount": "5.00"})
        with self.env():
            self.assertEqual(rp.order_status("ORD12345", post=ok)["status"], "SUCCESS")

    def test_an_answer_that_cannot_be_opened_names_the_key_to_check(self):
        _, post = self.fake(plain={"success": True, "payload": rp.encode("ab" * 32, {"success": True})})
        with self.env(), self.assertRaises(rp.RameePayError) as e:
            rp.balance(post=post)
        self.assertIn("Check the Encryption Key", str(e.exception))

    def test_bad_input_is_stopped_before_anything_is_sent(self):
        seen, post = self.fake({})
        with self.env():
            for fn in (lambda: rp.generate_order(0, "ORD12345", post=post), lambda: rp.generate_order(5, "ab", post=post),
                       lambda: rp.order_status("bad id!", post=post),
                       lambda: rp.withdraw_to_account(name="A", mobile="123", account="1", ifsc="HDFC0000123", amount=5, orderid="PO1", post=post),
                       lambda: rp.withdraw_to_account(name="A", mobile="9876543210", account="1", ifsc="SHORT", amount=5, orderid="PO1", post=post)):
                with self.assertRaises(rp.RameePayError):
                    fn()
        self.assertEqual(seen, {})

    def test_missing_or_wrong_length_credentials_stop_the_call_without_showing_them(self):
        _, post = self.fake({})
        for env in ({**ENV, "RAMEEPAY_ENCRYPTION_KEY": "short"}, {**ENV, "RAMEEPAY_SIGNING_KEY": ""}, {**ENV, "RAMEEPAY_ENCRYPTION_KEY": "zz" * 32},
                    {"RAMEEPAY_AGENT_CODE": "TESTAGENT1234", "RAMEEPAY_ENCRYPTION_KEY": "k" * 32, "RAMEEPAY_SIGNING_KEY": ""}):
            with mock.patch.dict(os.environ, env):
                self.assertFalse(rp.configured())
                with self.assertRaises(rp.RameePayError) as e:
                    rp.balance(post=post)
            self.assertNotIn("short", str(e.exception))
            self.assertIn(".env", str(e.exception))
        with self.env():
            self.assertTrue(rp.configured())


class FakeRameePayServerTests(SimpleTestCase):
    """A local server that behaves as RameePay's V2 reference describes: it checks the headers, the signature and the nonce, and answers encrypted."""

    def setUp(self):
        import http.server
        import threading
        import time
        outer = self
        self.nonces, self.seen = set(), []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                h = {k.lower(): v for k, v in self.headers.items()}
                path = self.path[len("/v2"):]
                agent, ts, nonce = h.get("x-agent-code", ""), h.get("x-timestamp", ""), h.get("x-nonce", "")

                def plain(status, code, message):
                    raw = json.dumps({"success": False, "statusCode": code, "message": message}).encode()
                    self.send_response(status); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(raw)
                if agent != "TESTAGENT1234" or h.get("x-signature") != rp.sign(SIG, path, agent, ts, nonce, body.get("payload", "")):
                    return plain(401, 1101, "Unauthorized.")
                if abs(time.time() * 1000 - int(ts)) > 300000:
                    return plain(401, 1102, "Request expired or clock out of sync.")
                if nonce in outer.nonces:
                    return plain(401, 1104, "Duplicate request detected.")
                outer.nonces.add(nonce)
                want = rp.decode(ENC, body["payload"])
                outer.seen.append((path, want, h.get("user-agent")))
                result = ({"success": True, "statusCode": 1000, "url": "https://pay.example/tx/abc", "orderid": "RV2X", "merchantid": want["orderid"]} if path == "/order/generate"
                          else {"success": True, "statusCode": 1000, "payout_balance": 1, "unsettle_balance": 2, "settle_balance": 3})
                raw = json.dumps({"success": True, "payload": rp.encode(ENC, result)}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        patch = mock.patch.object(rp, "BASE_URL", f"http://127.0.0.1:{self.server.server_port}/v2")
        patch.start(); self.addCleanup(patch.stop)

    def test_real_http_round_trip_for_an_order_and_the_balance(self):
        with mock.patch.dict(os.environ, ENV):
            order = rp.generate_order(5000, "DEP1Xabc123", rurl="https://crm.example/back", note="Deposit 1")
            self.assertEqual((order["url"], order["merchantid"]), ("https://pay.example/tx/abc", "DEP1Xabc123"))
            self.assertEqual(rp.balance()["settle_balance"], 3)
        self.assertEqual([p for p, _, _ in self.seen], ["/order/generate", "/balance"])
        self.assertEqual(self.seen[0][1], {"amount": 5000.0, "orderid": "DEP1Xabc123", "rurl": "https://crm.example/back", "note": "Deposit 1"})
        self.assertEqual(self.seen[0][2], "stg-crm")

    def test_the_wrong_signing_key_is_refused_by_the_server_with_a_plain_reason(self):
        with mock.patch.dict(os.environ, {**ENV, "RAMEEPAY_SIGNING_KEY": "ab" * 32}), self.assertRaises(rp.RameePayError) as e:
            rp.balance()
        self.assertEqual(e.exception.code, 1101)
        self.assertIn("did not accept the agent code", str(e.exception))
        self.assertEqual(self.seen, [])
