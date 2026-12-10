"""Groups are set up from their names, learning from the groups the Owner already set up; unclear names are left alone."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from mt5 import automap
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption, MT5Group, ProductTier

BS = chr(92)


def g(*parts):
    return BS.join(parts)


class AutoMapTests(TestCase):
    def setUp(self):
        self.std = ProductTier.objects.create(name="Standard", sort_order=1, max_leverage=500)
        self.raw = ProductTier.objects.create(name="Raw Spread", sort_order=2)
        self.l200 = LeverageOption.objects.create(value=200)
        self.l500 = LeverageOption.objects.create(value=500)
        names = [g("real", "MX", "MX-A", "MX-STD-USD-A"), g("real", "MX", "MX-A", "MX-RAW-USD-A"),
                 g("real", "MX", "MX-70A30B", "MX-STD-USD-70A30B"), g("real", "MX", "MX-A", "MX-NOONPATEL-USD-A"),
                 g("demo", "CRM", "STG-Demo"), g("coverage", "pxm")]
        import_groups({"groups": [{"name": n, "currency": "USD"} for n in names], "total_accounts": 0}, "json")
        for name, product, lev in ((names[0], self.std, self.l200), (names[1], self.raw, self.l500)):
            m = GroupMapping.objects.get(group__name=name)
            m.kind, m.product, m.default_leverage, m.open_for_new_accounts = "live", product, lev, True
            m.save()
        self.names = names

    def test_name_parts_without_prefix_currency_and_book(self):
        self.assertEqual(automap.tokens(self.names[2]), ["STD"])
        self.assertEqual(automap.tokens(g("real", "SN", "SN-A", "SN-GIFNIFTY-DNL-NETT-USD-A")), ["GIFNIFTY", "DNL", "NETT"])

    def test_product_and_leverage_are_learned_from_set_up_groups_and_the_group_stays_closed(self):
        c = automap.choose(self.names[2])
        self.assertEqual((c.kind, c.book, c.product, c.leverage), ("live", "mixed", self.std, self.l200))
        self.assertTrue(automap.apply(c))
        m = GroupMapping.objects.get(group__name=self.names[2])
        self.assertTrue(m.is_mapped)
        self.assertFalse(m.open_for_new_accounts)                         # only the Owner opens a group
        self.assertIn("Set up automatically", m.notes)
        self.assertFalse(automap.apply(automap.choose(self.names[0])))    # a set-up group is never changed

    def test_unclear_names_and_non_client_groups_are_left_for_the_owner(self):
        c = automap.choose(self.names[3])
        self.assertIsNone(c.product)
        self.assertIn("left for the Owner", c.why)
        self.assertEqual(automap.choose(self.names[4]).kind, "demo")
        self.assertIn("not a client group", automap.choose(self.names[5]).why)

    def test_the_command_previews_first_and_saves_only_with_apply(self):
        out = StringIO()
        call_command("auto_map_groups", self.names[2], self.names[3], stdout=out)
        self.assertIn("PREVIEW: nothing saved. 1 group(s) need the Owner", out.getvalue())
        self.assertFalse(GroupMapping.objects.get(group__name=self.names[2]).is_mapped)
        call_command("auto_map_groups", self.names[2], self.names[3], "--apply", stdout=StringIO())
        self.assertTrue(GroupMapping.objects.get(group__name=self.names[2]).is_mapped)
        self.assertFalse(GroupMapping.objects.get(group__name=self.names[3]).is_mapped)

    def test_the_daily_check_sets_up_new_groups_by_itself(self):
        from mt5 import sync
        new = g("real", "MX", "MX-B", "MX-STD-USD-B")
        groups = [{"name": n, "currency": "USD"} for n in self.names + [new]]
        msg = sync.sync_groups(force=True, fetch=lambda: {"groups": groups, "total_accounts": 0})
        self.assertIn("closed until the Owner opens them", msg)
        m = GroupMapping.objects.get(group__name=new)
        self.assertEqual((m.product, m.kind, m.open_for_new_accounts), (self.std, "live", False))
        self.assertEqual(sync.new_groups_waiting(), [])                    # set up, so no notice
