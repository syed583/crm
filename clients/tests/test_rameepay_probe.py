import io
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from clients import rameepay


class RameePayProbeTests(SimpleTestCase):
    def run_probe(self, locked_with):
        env = {"RAMEEPAY_AGENT_CODE": "AG1", "RAMEEPAY_ACCESS_KEY": "k" * 32}
        answer = {"success": True, "data": rameepay.encode(locked_with, {"payout_balance": 12345})}
        out = io.StringIO()
        with mock.patch.dict("os.environ", env), mock.patch.object(rameepay, "_post_json", return_value=answer):
            call_command("rameepay_probe", stdout=out)
        return out.getvalue()

    def test_right_key_is_found_and_nothing_secret_is_printed(self):
        text = self.run_probe("k" * 32)
        self.assertIn("WORKS WITH", text)
        self.assertNotIn("12345", text)
        self.assertNotIn("k" * 32, text)
        self.assertNotIn("AG1", text)

    def test_wrong_key_says_so(self):
        self.assertIn("NOTHING OPENS THE ANSWER", self.run_probe("z" * 32))
