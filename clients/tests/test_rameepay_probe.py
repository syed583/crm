import io
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase

from clients import rameepay
from clients.tests.test_rameepay import ENC, ENV, SIG


class RameePayProbeTests(SimpleTestCase):
    def run_probe(self, answer=None, env=ENV):
        out = io.StringIO()
        with mock.patch.dict("os.environ", env), mock.patch.object(rameepay, "_post_json", return_value=answer):
            call_command("rameepay_probe", stdout=out)
        return out.getvalue()

    def test_good_answer_says_works_and_nothing_secret_or_any_amount_is_printed(self):
        text = self.run_probe({"success": True, "payload": rameepay.encode(ENC, {"success": True, "statusCode": 1000, "payout_balance": 12345})})
        self.assertIn("WORKS", text)
        for secret in ("12345", ENC, SIG, ENV["RAMEEPAY_AGENT_CODE"]):
            self.assertNotIn(secret, text)

    def test_a_refusal_shows_rameepays_code_and_the_plain_reason(self):
        text = self.run_probe({"success": False, "statusCode": 1103, "message": "Unauthorized: IP not allowed."})
        self.assertIn("REFUSED (RameePay code 1103)", text)
        self.assertIn("IP not allowed", text)

    def test_missing_keys_say_which_is_missing_without_calling_rameepay(self):
        with mock.patch.object(rameepay, "_post_json") as sent:
            text = self.run_probe(env={"RAMEEPAY_AGENT_CODE": "TESTAGENT1234", "RAMEEPAY_ENCRYPTION_KEY": ENC, "RAMEEPAY_SIGNING_KEY": ""})
        sent.assert_not_called()
        self.assertIn("Signing Key NO", text)
        self.assertIn("NOT SET UP", text)
