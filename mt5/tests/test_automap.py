"""Groups are set up from their names, learning from the groups the Owner already set up; unclear names are left alone."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings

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
        with override_settings(CRM_MT5_FAKE="1"):
            call_command("auto_map_groups", self.names[2], stdout=out)
            self.assertIn("PREVIEW: nothing saved", out.getvalue())
            self.assertFalse(GroupMapping.objects.get(group__name=self.names[2]).is_mapped)
            call_command("auto_map_groups", self.names[2], "--apply", stdout=StringIO())
        self.assertTrue(GroupMapping.objects.get(group__name=self.names[2]).is_mapped)

    def test_a_group_in_the_mx_b_folder_is_b_book_and_a_chosen_book_is_never_changed(self):
        jain, chosen = g("real", "MX", "MX-B", "MX-30-STD-USD-B_Jain"), g("real", "MX", "MX-B", "MX-30-USD-B-CME_LM Jain")
        import_groups({"groups": [{"name": n, "currency": "USD"} for n in self.names + [jain, chosen]], "total_accounts": 0}, "json")
        self.assertEqual(GroupMapping.objects.get(group__name=jain).book, "B")
        # what the name itself says still wins over the folder
        self.assertEqual(GroupMapping.suggest_book(g("real", "MX", "MX-B", "MX-STD-USD-70A30B")), "mixed")
        self.assertEqual(GroupMapping.suggest_book(g("real", "MX", "MX-S", "MX-30-STD-USD-B_Jain")), "")
        GroupMapping.objects.filter(group__name=chosen).update(book="mixed")          # the Owner's own choice
        automap.apply(automap.choose(chosen))
        self.assertEqual(GroupMapping.objects.get(group__name=chosen).book, "mixed")

    def test_the_daily_check_sets_up_new_groups_by_itself(self):
        from mt5 import sync
        new = g("real", "MX", "MX-B", "MX-STD-USD-B")
        groups = [{"name": n, "currency": "USD"} for n in self.names + [new]]
        with override_settings(CRM_MT5_FAKE="1"):
            msg = sync.sync_groups(force=True, fetch=lambda: {"groups": groups, "total_accounts": 0})
        self.assertIn("Set up automatically (closed for new accounts)", msg)
        m = GroupMapping.objects.get(group__name=new)
        self.assertEqual((m.product, m.kind, m.open_for_new_accounts), (self.std, "live", False))


@override_settings(CRM_MT5_FAKE="1")
class MemberMapTests(TestCase):
    """When the name says nothing, the group's accounts and symbols decide."""

    def setUp(self):
        from mt5.manager_service import _FAKE_ACCOUNTS, _FAKE_SYMBOLS
        self.accounts, self.symbols = _FAKE_ACCOUNTS, _FAKE_SYMBOLS
        self.gold = ProductTier.objects.create(name="Gold", sort_order=1)
        self.crypto = ProductTier.objects.create(name="Silver", sort_order=2)
        self.l200 = LeverageOption.objects.create(value=200)
        self.l100 = LeverageOption.objects.create(value=100)
        self.forex_group, self.coin_group = g("real", "BB", "BB-A", "BB-50-USD-A"), g("real", "SC", "SC-A", "SC-10-USD-A")
        self.unclear_fx, self.unclear_coin = g("real", "MX", "MX-A", "MX-NOONPATEL-USD-A"), g("real", "MX", "MX-A", "MX-CRYPTO-DNL-USD-A")
        import_groups({"groups": [{"name": n, "currency": "USD"} for n in (self.forex_group, self.coin_group, self.unclear_fx, self.unclear_coin)]}, "json")
        for name, product in ((self.forex_group, self.gold), (self.coin_group, self.crypto)):
            m = GroupMapping.objects.get(group__name=name)
            m.kind, m.product = "live", product
            m.save()
        fx = {s: (100000.0, "USD") for s in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")}
        coins = {s: (1.0, "USD") for s in ("BTCUSD", "ETHUSD", "SOLUSD")}
        self.symbols.update({self.forex_group: fx, self.unclear_fx: dict(fx), self.coin_group: coins, self.unclear_coin: {**coins, "XRPUSD": (1.0, "USD")}})
        for login, group, lev in ((881001, self.unclear_fx, 200), (881002, self.unclear_fx, 200), (881003, self.unclear_fx, 100)):
            self.accounts[login] = {"name": "T", "email": "", "group": group, "leverage": lev, "balance": 0.0, "credit": 0.0, "deals": []}
        self.addCleanup(lambda: [self.symbols.pop(n, None) for n in (self.forex_group, self.unclear_fx, self.coin_group, self.unclear_coin)])
        self.addCleanup(lambda: [self.accounts.pop(n, None) for n in (881001, 881002, 881003)])

    def test_symbols_decide_the_product_and_accounts_decide_the_leverage(self):
        chosen = {c.group: c for c in automap.auto_map_all()}
        fx, coin = chosen[self.unclear_fx], chosen[self.unclear_coin]
        self.assertEqual((fx.product, fx.leverage), (self.gold, self.l200))          # 2 of its 3 accounts use 1:200
        self.assertIn("alike", fx.why)
        self.assertEqual(coin.product, self.crypto)                                  # its coins match the coin group
        for name in (self.unclear_fx, self.unclear_coin):
            m = GroupMapping.objects.get(group__name=name)
            self.assertTrue(m.is_mapped)
            self.assertFalse(m.open_for_new_accounts)                                # never opened by itself

    def test_the_product_its_accounts_already_have_wins(self):
        from django.contrib.auth import get_user_model
        from clients.models import Client, TradingAccount
        c = Client.objects.create(user=get_user_model().objects.create_user("x", password="p" * 12), country="AE")
        grp = MT5Group.objects.get(name=self.unclear_fx)
        TradingAccount.objects.create(client=c, login=881001, kind="live", group=grp, leverage=200, backend="fake", product=self.crypto)
        choice = {c.group: c for c in automap.auto_map_all()}[self.unclear_fx]
        self.assertEqual(choice.product, self.crypto)
        self.assertIn("on this product in the CRM", choice.why)

    def test_a_weak_symbol_likeness_sets_no_product_and_old_weak_matches_can_be_cleared(self):
        from mt5.manager_service import _FAKE_SYMBOLS
        odd = g("real", "SN", "SN-A", "SN-GIFNIFTY-DNL-NETT-USD-A")
        import_groups({"groups": [{"name": n, "currency": "USD"} for n in (self.forex_group, self.coin_group, self.unclear_fx, self.unclear_coin, odd)]}, "json")
        _FAKE_SYMBOLS[odd] = {"GIFNIFTY": (1.0, "USD")}
        self.addCleanup(_FAKE_SYMBOLS.pop, odd, None)
        choice = {c.group: c for c in automap.auto_map_all()}[odd]
        self.assertIsNone(choice.product)                                            # 0% alike: no guess
        self.assertIn("trades only 1 symbol(s), too few to match a product", choice.why)
        self.assertFalse(GroupMapping.objects.get(group__name=odd).is_mapped)
        # a match saved before the 30% rule is taken back; a strong one and an open one are kept
        weak = GroupMapping.objects.get(group__name=self.unclear_coin)
        weak.product, weak.notes = self.gold, "Set up automatically from the name: its 2 symbols are 1% alike the symbols of this product's groups"
        weak.save()
        strong = GroupMapping.objects.get(group__name=self.unclear_fx)
        self.assertIn("100% alike", strong.notes)
        out = StringIO()
        call_command("auto_map_groups", "--clear-weak", stdout=out)
        self.assertIn("PREVIEW: 1 group(s) would lose their product", out.getvalue())
        call_command("auto_map_groups", "--clear-weak", "--apply", stdout=StringIO())
        weak.refresh_from_db()
        strong.refresh_from_db()
        self.assertIsNone(weak.product)
        self.assertIn("only 1% alike (30% needed)", weak.notes)
        self.assertFalse(weak.open_for_new_accounts)
        self.assertEqual(strong.product, self.gold)
