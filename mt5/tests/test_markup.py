"""Markup per family on a real layout: the setting's path name decides its family when it says, the symbols otherwise."""

from django.test import SimpleTestCase

from mt5.markup import MarkupError, families_of_entries, plan

BS = chr(92)
ROOT = "Symbols-M"


def p(*parts):
    return BS.join((ROOT,) + parts)


# the symbol settings of real\MX\MX-A\MX-STD-USD-A on the live server (11 Dec 2026)
ENTRIES = [(p(name, "*"), 15) for name in (
    "SPOT GOLD & BULLIONS", "Cryptocurrencies-m", "Futures Major Indices Mini-M", "Futures Metals-M", "Indices-M", "Shares-M", "Forex-M",
    "Futures Bullion-1oz", "Metals-MA2", "Metals-M", "Futures Bullion-10oz", "Futures Bullion-10g", "Futures Bullion-100g", "Futures Bullion-1g",
    "Futures Bullion-1kg")]
# a few of its symbols, with names the CRM's symbol sorting does not all recognise (coins, index futures)
SYMBOLS = {
    "XAUUSD.m": p("Metals-M", "XAUUSD.m"), "XAGUSD.m": p("Metals-M", "XAGUSD.m"),
    "BTCUSD.m": p("Cryptocurrencies-m", "BTCUSD.m"), "1000PEPEUSD.m": p("Cryptocurrencies-m", "1000PEPEUSD.m"),
    "AAVEUSD.m": p("Cryptocurrencies-m", "AAVEUSD.m"),
    "ESZ26.m": p("Futures Major Indices Mini-M", "ESZ26.m"), "NQZ26.m": p("Futures Major Indices Mini-M", "NQZ26.m"),
    "DE40.m": p("Indices-M", "DE40.m"),
    "EURUSD.m": p("Forex-M", "EURUSD.m"), "AAPLUS.m": p("Shares-M", "AAPLUS.m"),
    "GCG27.m": p("Futures Metals-M", "GCG27.m"), "SIH27.m": p("Futures Metals-M", "SIH27.m"),
    "XAUUSD_1oz.m": p("Futures Bullion-1oz", "XAUUSD_1oz.m"), "GC1gG27.m": p("SPOT GOLD & BULLIONS", "GC1gG27.m"),
}


class RealLayoutTests(SimpleTestCase):
    def test_the_path_name_decides_the_family(self):
        fams = families_of_entries(ENTRIES, SYMBOLS)
        self.assertEqual(fams[p("Cryptocurrencies-m", "*")], {"crypto"})
        self.assertEqual(fams[p("Futures Major Indices Mini-M", "*")], {"indices"})
        self.assertEqual(fams[p("Indices-M", "*")], {"indices"})
        self.assertEqual(fams[p("Shares-M", "*")], {"other"})
        self.assertEqual(fams[p("Forex-M", "*")], {"forex"})
        self.assertEqual(fams[p("SPOT GOLD & BULLIONS", "*")], {"gold"})
        self.assertEqual(fams[p("Futures Bullion-1oz", "*")], {"gold"})
        self.assertEqual(fams[p("Metals-M", "*")], {"gold", "silver"})               # "Metals" alone: the symbols decide
        self.assertEqual(fams[p("Futures Metals-M", "*")], {"gold", "silver"})
        self.assertEqual(fams[p("Futures Bullion-1kg", "*")], set())                  # no symbol of this sample: left as it is

    def test_only_the_real_gold_and_silver_mixes_are_refused(self):
        markups = {"forex": 10, "gold": 20, "silver": 15, "crypto": 30, "indices": 5, "other": 2}
        with self.assertRaises(MarkupError) as caught:
            plan(ENTRIES, SYMBOLS, markups)
        text = str(caught.exception)
        self.assertIn(p("Metals-M", "*"), text)
        self.assertIn(p("Futures Metals-M", "*"), text)
        self.assertNotIn("Cryptocurrencies", text)
        self.assertNotIn("Indices", text)

    def test_with_the_same_markup_for_gold_and_silver_every_family_gets_its_own(self):
        wanted = plan(ENTRIES, SYMBOLS, {"forex": 10, "gold": 20, "silver": 20, "crypto": 30, "indices": 5, "other": 2})
        self.assertEqual(wanted[p("Cryptocurrencies-m", "*")], 30)
        self.assertEqual((wanted[p("Indices-M", "*")], wanted[p("Futures Major Indices Mini-M", "*")]), (5, 5))
        self.assertEqual((wanted[p("Metals-M", "*")], wanted[p("SPOT GOLD & BULLIONS", "*")]), (20, 20))
        self.assertEqual((wanted[p("Forex-M", "*")], wanted[p("Shares-M", "*")]), (10, 2))
