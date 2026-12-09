"""RameePay: the encrypted envelope follows RameePay's own layout, and every call is checked before it is sent. No network is used."""

import base64
import json
import os
from unittest import mock

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.test import SimpleTestCase

from clients import rameepay as rp

KEY = "k" * 32


class RameePayTests(SimpleTestCase):
    def test_the_layout_is_iv_then_tag_then_ciphertext_and_round_trips(self):
        iv = b"\x01" * 12
        encryptor = Cipher(algorithms.AES(KEY.encode()), modes.GCM(iv)).encryptor()
        ct = encryptor.update(b'{"a":1}') + encryptor.finalize()
        by_hand = base64.b64encode(iv + encryptor.tag + ct).decode()            # what the Node.js sample builds
        self.assertEqual(rp.decode(KEY, by_hand), {"a": 1})
        sent = rp.encode(KEY, {"amount": 5, "orderid": "ORD1"})
        raw = base64.b64decode(sent)
        self.assertEqual(len(raw), 12 + 16 + len(json.dumps({"amount": 5, "orderid": "ORD1"}, separators=(",", ":"))))
        self.assertEqual(rp.decode(KEY, sent), {"amount": 5, "orderid": "ORD1"})
        self.assertNotEqual(rp.encode(KEY, {"a": 1}), rp.encode(KEY, {"a": 1}))   # a fresh IV every call
        with self.assertRaises(rp.RameePayError):
            rp.decode("z" * 32, sent)                                              # a wrong key is refused, not guessed

    def fake(self, result=None, plain=None):
        seen = {}

        def post(url, body):
            seen["url"], seen["body"] = url, body
            return plain if plain is not None else {"success": True, "data": rp.encode(KEY, result or {})}
        return seen, post

    def env(self):
        return mock.patch.dict(os.environ, {"RAMEEPAY_AGENT_CODE": "AGENT1", "RAMEEPAY_ACCESS_KEY": KEY})

    def test_generate_order_sends_the_agent_code_and_an_encrypted_body_only(self):
        seen, post = self.fake({"success": True, "url": "https://pay.example/x", "orderid": "R1", "merchantid": "ORD12345"})
        with self.env():
            out = rp.generate_order(499, "ORD12345", rurl="https://crm.example/back", note="Deposit", post=post)
        self.assertEqual(out["url"], "https://pay.example/x")
        self.assertEqual(seen["url"], "https://apis.rameepay.io/order/generate")
        self.assertEqual(sorted(seen["body"]), ["agentCode", "reqData"])
        self.assertNotIn("499", json.dumps(seen["body"]))                          # the amount travels only inside the ciphertext
        self.assertEqual(rp.decode(KEY, seen["body"]["reqData"]), {"amount": 499.0, "orderid": "ORD12345", "rurl": "https://crm.example/back", "note": "Deposit"})

    def test_balance_sends_no_request_data(self):
        seen, post = self.fake({"success": True, "payout_balance": 10, "unsettle_balance": 0, "settle_balance": 5})
        with self.env():
            self.assertEqual(rp.balance(post=post)["payout_balance"], 10)
        self.assertEqual(seen["body"], {"agentCode": "AGENT1"})

    def test_refusals_are_raised_in_rameepays_own_words_and_plain_errors_too(self):
        _, post = self.fake({"success": False, "message": "Insufficient balance"})
        with self.env(), self.assertRaises(rp.RameePayError) as e:
            rp.withdraw_to_account(name="A B", mobile="9876543210", account="123", ifsc="HDFC0000123", amount=5, orderid="PO1", post=post)
        self.assertEqual(str(e.exception), "Insufficient balance")
        _, plain = self.fake(plain={"success": False, "message": "Invalid agent"})
        with self.env(), self.assertRaises(rp.RameePayError) as e:
            rp.balance(post=plain)
        self.assertEqual(str(e.exception), "Invalid agent")
        _, ok = self.fake({"orderid": "R1", "status": "SUCCESS", "amount": 5})      # a good status answer has no success field
        with self.env():
            self.assertEqual(rp.order_status("ORD12345", post=ok)["status"], "SUCCESS")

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

    def test_missing_or_short_credentials_stop_the_call_without_showing_them(self):
        _, post = self.fake({})
        with mock.patch.dict(os.environ, {"RAMEEPAY_AGENT_CODE": "AGENT1", "RAMEEPAY_ACCESS_KEY": "short"}):
            with self.assertRaises(rp.RameePayError) as e:
                rp.balance(post=post)
        self.assertNotIn("short", str(e.exception))
        self.assertIn(".env", str(e.exception))
