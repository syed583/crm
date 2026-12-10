"""Sumsub: the signature follows the documentation, calls are checked before use, and no secret leaks. No network is used."""

import hashlib
import hmac
import os
from unittest import mock

from django.test import SimpleTestCase

from clients import sumsub

ENV = {"SUMSUB_APP_TOKEN": "tok-123", "SUMSUB_SECRET_KEY": "sec-456"}


class SumsubTests(SimpleTestCase):
    def test_the_signature_is_hmac_sha256_of_timestamp_method_address_and_body(self):
        expected = hmac.new(b"sec-456", b"1700000000" + b"POST" + b"/resources/applicants?levelName=basic" + b'{"a":1}', hashlib.sha256).hexdigest()
        self.assertEqual(sumsub.sign("sec-456", "1700000000", "post", "/resources/applicants?levelName=basic", b'{"a":1}'), expected)
        self.assertEqual(sumsub.sign("s", "1", "GET", "/x"), hmac.new(b"s", b"1GET/x", hashlib.sha256).hexdigest())      # no body for a GET

    def sender(self, status=200, data=b"{}"):
        seen = {}

        def send(method, uri, body, headers):
            seen.update(method=method, uri=uri, body=body, headers=headers)
            return status, data
        return seen, send

    def test_every_call_carries_the_token_a_timestamp_and_a_matching_signature(self):
        seen, send = self.sender(200, b'{"token": "t-1"}')
        with mock.patch.dict(os.environ, ENV):
            self.assertEqual(sumsub.access_token("client7", "basic-kyc", send=send), "t-1")
        h = seen["headers"]
        self.assertEqual((seen["method"], seen["uri"]), ("POST", "/resources/accessTokens/sdk"))
        self.assertEqual((h["X-App-Token"], h["X-App-Access-Ts"]), ("tok-123", h["X-App-Access-Ts"]))
        self.assertEqual(h["X-App-Access-Sig"], sumsub.sign("sec-456", h["X-App-Access-Ts"], "POST", seen["uri"], seen["body"]))
        self.assertIn(b'"userId":"client7"', seen["body"])
        self.assertNotIn("sec-456", repr(h))                                  # the secret itself is never sent

    def test_the_connection_check_reads_the_answer_without_changing_anything(self):
        with mock.patch.dict(os.environ, ENV):
            for status, ok in ((404, True), (200, True), (401, False), (403, False), (500, False)):
                seen, send = self.sender(status)
                good, text = sumsub.check_connection(send=send)
                self.assertEqual((good, seen["method"]), (ok, "GET"))
                self.assertNotIn("sec-456", text)
                self.assertNotIn("tok-123", text)

    def test_applicants_are_made_or_found_and_failures_say_so(self):
        with mock.patch.dict(os.environ, ENV):
            _, send = self.sender(201, b'{"id": "app-9"}')
            self.assertEqual(sumsub.create_applicant("client7", "basic-kyc", send=send), "app-9")
            calls = []

            def conflict_then_find(method, uri, body, headers):
                calls.append(method)
                return (409, b"{}") if method == "POST" else (200, b'{"id": "app-3"}')
            self.assertEqual(sumsub.create_applicant("client7", "basic-kyc", send=conflict_then_find), "app-3")
            self.assertEqual(calls, ["POST", "GET"])
            _, send = self.sender(400)
            with self.assertRaises(sumsub.SumsubError):
                sumsub.create_applicant("client7", "basic-kyc", send=send)

    def test_missing_keys_stop_the_call_and_webhooks_are_checked_in_constant_time(self):
        with mock.patch.dict(os.environ, {"SUMSUB_APP_TOKEN": "", "SUMSUB_SECRET_KEY": ""}):
            self.assertFalse(sumsub.configured())
            with self.assertRaises(sumsub.SumsubError) as e:
                sumsub.check_connection()
            self.assertIn(".env", str(e.exception))
        body = b'{"type":"applicantReviewed","reviewResult":{"reviewAnswer":"GREEN"}}'
        good = hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()
        self.assertTrue(sumsub.webhook_is_genuine(body, good, "HMAC_SHA256_HEX", "hook-secret"))
        self.assertTrue(sumsub.webhook_is_genuine(body, good.upper(), "hmac_sha256_hex", "hook-secret"))
        self.assertFalse(sumsub.webhook_is_genuine(body + b" ", good, "HMAC_SHA256_HEX", "hook-secret"))      # a changed body fails
        self.assertFalse(sumsub.webhook_is_genuine(body, good, "HMAC_SHA256_HEX", "other"))
        self.assertFalse(sumsub.webhook_is_genuine(body, good, "UNKNOWN", "hook-secret"))
        self.assertFalse(sumsub.webhook_is_genuine(body, "", "HMAC_SHA256_HEX", "hook-secret"))
