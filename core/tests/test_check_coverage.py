"""check_coverage: field names and sums of what the bridge answers for the coverage platform (reads only)."""

from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase

from core.management.commands.check_coverage import field_names, login_field, money_fields, sums

ROWS = [{"Login": 7, "Profit": 10.5, "Swap": -1.0, "Commission": -2.0, "Comment": "x", "Flag": True},
        {"Login": 7, "Profit": -4.0, "Swap": -0.5, "Commission": 0.0, "Comment": "y", "Flag": False},
        {"Login": 8, "Profit": 1.0, "Swap": 0.0, "Commission": -1.0, "Comment": "z", "Flag": True}]


class Helpers(SimpleTestCase):
    def test_fields_logins_and_sums(self):
        self.assertEqual(field_names(ROWS), ["Login", "Profit", "Swap", "Commission", "Comment", "Flag"])
        self.assertEqual(money_fields(ROWS), ["Profit", "Swap", "Commission"])
        self.assertEqual(login_field(ROWS), "Login")
        s = sums(ROWS)
        self.assertEqual(s["total"], {"Profit": 7.5, "Swap": -1.5, "Commission": -3.0})
        self.assertEqual(s["by_login"][7], {"Profit": 6.5, "Swap": -1.5, "Commission": -2.0})


class Printout(SimpleTestCase):
    def test_the_command_prints_the_platform_and_the_three_answers_and_survives_a_refused_call(self):
        from portal.bridge import BridgeError
        out = StringIO()
        with mock.patch("portal.tp_api.platforms", return_value=[{"Name": "Cov", "Type": 4}, {"Name": "Live", "Type": 0}]), \
                mock.patch("portal.tp_api.mt5_users", return_value=[{"Login": 7, "Group": "g"}]), \
                mock.patch("portal.tp_api.mt5_deals", return_value=ROWS), \
                mock.patch("portal.tp_api.deals", side_effect=BridgeError("no such call")):
            call_command("check_coverage", "--from", "2026-12-14", "--to", "2026-12-14", stdout=out)
        text = out.getvalue()
        self.assertIn("Platform: Cov", text)
        self.assertIn("rows: 3", text)
        self.assertIn("Profit 7.50", text)
        self.assertIn("not answered: no such call", text)
