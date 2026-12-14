"""The arithmetic of a partner settlement."""

import random
from decimal import Decimal as D

from django.test import SimpleTestCase

from clients.partner_split import checked, divide, in_inr, labels, number, shares
from clients.services import AccountRuleError


class PartnerSplitTests(SimpleTestCase):
    def test_a_win_is_received_from_the_lp_and_comes_out_of_our_pocket(self):
        pcts = shares("50", "20", "30")
        parts = divide(D("1000.00"), *pcts)
        self.assertEqual(parts, {"partner": D("500.00"), "a": D("200.00"), "b": D("300.00")})
        text = labels(parts)
        self.assertEqual((text["a"], text["b"], text["settle"], text["settle_amount"]),
                         ("receive from LP", "comes out of our pocket", "We pay the partner", D("500.00")))

    def test_a_loss_is_paid_to_the_lp_and_goes_into_our_pocket(self):
        parts = divide(D("-1000.00"), *shares("70", "10", "20"))
        self.assertEqual(parts, {"partner": D("-700.00"), "a": D("-100.00"), "b": D("-200.00")})
        text = labels(parts)
        self.assertEqual((text["a"], text["b"], text["settle"], text["settle_amount"]),
                         ("pay LP", "goes into our pocket", "Partner pays us", D("300.00")))

    def test_the_worked_example(self):
        parts = divide(D("-20000"), *shares("50", "10", "40"))
        self.assertEqual(parts, {"partner": D("-10000.00"), "a": D("-2000.00"), "b": D("-8000.00")})
        self.assertEqual(labels(parts)["settle_amount"], D("10000.00"))
        self.assertEqual(sum(parts.values()), D("-20000"))

    def test_rupees_are_only_a_display_of_the_dollar_figures(self):
        parts = divide(D("-250.00"), *shares("50", "10", "40"))
        self.assertEqual([in_inr(parts[k], D("80")) for k in ("partner", "a", "b")], [D("-10000.00"), D("-2000.00"), D("-8000.00")])
        self.assertIsNone(in_inr(parts["a"], None))

    def test_a_split_that_is_not_100_is_refused(self):
        for split in (("50", "10", "30"), ("50", "10", "41"), ("", "50", "50"), ("-10", "60", "50"), ("101", "0", "-1"), ("x", "50", "50")):
            with self.assertRaises(AccountRuleError, msg=split):
                shares(*split)
        with self.assertRaisesMessage(AccountRuleError, "must be 100%. It is 90% now."):
            shares("50", "10", "30")

    def test_the_parts_always_add_up_to_the_result(self):
        rng = random.Random(7)
        for _ in range(3000):
            c = rng.randint(0, 10000)
            a = rng.randint(0, 10000 - c)
            pcts = tuple(D(v) / 100 for v in (c, a, 10000 - c - a))
            result = D(rng.randint(-10**9, 10**9)) / 100
            parts = divide(result, *pcts)
            self.assertEqual(sum(parts.values()), result, (result, pcts))
            self.assertTrue(checked(result, parts, pcts), (result, pcts))
            for key, pct in zip(("partner", "a", "b"), pcts):
                if not pct:
                    self.assertEqual(parts[key], 0, (result, pcts))

    def test_typed_numbers(self):
        self.assertEqual(number("-20,000.505", "Result"), D("-20000.51"))
        self.assertEqual(str(number("-0", "Result")), "0.00")
        for bad in ("", "abc", "NaN", "Infinity", "1e30"):
            with self.assertRaises(AccountRuleError, msg=bad):
                number(bad, "Result")
