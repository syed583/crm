"""add_leverage_options adds the MT5 leverage values (1:1 to 1:5000); forms only offer what the product allows."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from mt5.models import MT5_LEVERAGES, LeverageOption


def run(*args):
    out = StringIO()
    call_command("add_leverage_options", *args, stdout=out)
    return out.getvalue()


class LeverageOptionsTests(TestCase):
    def setUp(self):
        LeverageOption.objects.create(value=100, sort_order=0)
        LeverageOption.objects.create(value=500, sort_order=1, active=False)      # the Owner switched this one off

    def test_preview_then_apply_adds_every_mt5_value_and_keeps_the_owners_choices(self):
        out = run()
        self.assertIn("To add: 1:1, 1:2, 1:3", out)
        self.assertIn("1:5000", out)
        self.assertIn("PREVIEW", out)
        self.assertEqual(LeverageOption.objects.count(), 2)
        run("--apply")
        self.assertEqual(sorted(LeverageOption.objects.values_list("value", flat=True)), sorted(MT5_LEVERAGES))
        self.assertFalse(LeverageOption.objects.get(value=500).active)                # still off
        self.assertTrue(LeverageOption.objects.get(value=5000).active)
        self.assertEqual(list(LeverageOption.objects.values_list("value", flat=True))[:3], [1, 2, 3])   # smallest first
        self.assertIn("To add: none", run())                                          # running it again adds nothing

    def test_the_leverage_list_is_a_plain_list_on_both_forms(self):
        from clients.forms import OpenAccountForm
        for staff in (False, True):
            self.assertEqual(OpenAccountForm(kind="live", staff=staff).fields["leverage"].widget.attrs.get("data-plain"), "1")
