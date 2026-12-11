"""IB spread: partner picks a spread, invited clients open in that group, partner earns from their closed trades."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, TradingAccount
from clients.services import open_account
from clients.tests import make_owner
from ib.models import IBCommission, IBPlan, IBProfile, IBSpreadOption
from ib.services import apply_for_ib, approve_ib, run_commissions
from mt5 import admin_service
from mt5.importer import import_groups
from mt5.manager_service import DealInfo, _FAKE_ACCOUNTS
from mt5.models import GroupMapping, LeverageOption, MT5Group
from mt5.tests.test_importer import SAMPLE

BS = chr(92)


@override_settings(CRM_MT5_FAKE="1")
class IBSpreadTests(TestCase):
    def setUp(self):
        admin_service._FAKE_GROUPS.clear()
        admin_service._FAKE_SPREADS.clear()
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.mapping = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.mapping.kind, self.mapping.open_for_new_accounts = "live", True
        self.mapping.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("ivy", password="p" * 12, first_name="Ivy", email="ivy@x.io")
        self.partner = Client.objects.create(user=u, country="AE", kyc_status="approved")
        acc, _ = open_account(self.partner, self.mapping, self.lev, "live", actor=self.staff)
        plan = IBPlan.objects.create(name="Base", per_lot=Decimal("2"))
        self.ib = approve_ib(apply_for_ib(self.partner), plan=plan, payout_account=acc, actor=self.staff)

    def _add_option(self, **extra):
        self.client.force_login(self.staff)
        data = {"action": "add", "name": "Standard +10", "markup_points": "10", "usd_per_lot": "7", "how": "new",
                "new_name": BS.join(["real", "IB", "Spread-10"]), "template": self.mapping.group.name, "confirm": "on"}
        data.update(extra)
        return self.client.post(reverse("ib_spreads"), data, follow=True)

    def test_owner_creates_spread_group_with_markup(self):
        r = self._add_option(confirm="")
        self.assertContains(r, "Tick the box")
        self.assertFalse(IBSpreadOption.objects.exists())
        self._add_option()
        o = IBSpreadOption.objects.get()
        self.assertEqual((o.markup_points, o.usd_per_lot, o.group.name), (10, Decimal("7"), BS.join(["real", "IB", "Spread-10"])))
        self.assertEqual(admin_service._FAKE_SPREADS[o.group.name], 10)
        self.assertFalse(GroupMapping.objects.get(group=o.group).open_for_new_accounts)     # only invited clients go there

    def test_spread_options_page_lists_the_symbols_of_each_group_by_family(self):
        from mt5.manager_service import _FAKE_SYMBOLS
        self._add_option()
        group = IBSpreadOption.objects.get().group
        _FAKE_SYMBOLS[group.name] = {"EURUSD": (100000.0, "USD"), "XAUUSD": (100.0, "USD"), "US30": (1.0, "USD")}
        try:
            r = self.client.get(reverse("ib_spreads"))
        finally:
            _FAKE_SYMBOLS.pop(group.name, None)
        self.assertContains(r, "Symbols in this group")
        self.assertContains(r, "(3 symbols)")
        for text in ("<code", "EURUSD", "XAUUSD", "US30", "Forex", "Gold", "Indices"):
            self.assertContains(r, text)

    def test_partner_picks_a_group_and_sees_only_that_groups_symbols(self):
        from mt5.manager_service import _FAKE_SYMBOLS
        self._add_option()
        self._add_option(name="Wide +20", markup_points="20", usd_per_lot="12", new_name=BS.join(["real", "IB", "Spread-20"]))
        first, second = IBSpreadOption.objects.order_by("pk")
        _FAKE_SYMBOLS[first.group.name] = {"EURUSD": (100000.0, "USD"), "XAUUSD": (100.0, "USD")}
        _FAKE_SYMBOLS[second.group.name] = {"US30": (1.0, "USD"), "BTCUSD": (1.0, "USD"), "GBPJPY": (100000.0, "JPY")}
        MT5Group.objects.filter(pk__in=[first.group.pk, second.group.pk]).update(symbols_at=None)     # read fresh from the server
        try:
            self.client.force_login(self.partner.user)
            self.client.post(reverse("partner_home"), {"action": "spread", "spread": second.pk})
            r = self.client.get(reverse("partner_home"))
        finally:
            _FAKE_SYMBOLS.pop(first.group.name, None)
            _FAKE_SYMBOLS.pop(second.group.name, None)
        page = r.content.decode()
        self.assertContains(r, "What your clients can trade")
        first_part = page[page.index("<strong>Standard +10</strong>"):page.index("<strong>Wide +20</strong>")]
        second_part = page[page.index("<strong>Wide +20</strong>"):page.index("</details>", page.index("<strong>Wide +20</strong>"))]
        self.assertIn("(2 symbols)", first_part)
        for name in ("EURUSD", "XAUUSD"):
            self.assertIn(name, first_part)
            self.assertNotIn(name, second_part)
        self.assertIn("(3 symbols, your choice)", second_part)
        for name in ("US30", "BTCUSD", "GBPJPY"):
            self.assertIn(name, second_part)
            self.assertNotIn(name, first_part)
        self.assertNotIn('name="symbol', page)                           # nothing to tick: the group decides the symbols

    def test_invite_link_then_spread_group_then_earnings(self):
        self._add_option()
        option = IBSpreadOption.objects.get()
        # the partner picks the spread on their partner page and sees their link
        self.client.force_login(self.partner.user)
        r = self.client.post(reverse("partner_home"), {"action": "spread", "spread": option.pk}, follow=True)
        self.assertContains(r, "Spread saved")
        self.assertContains(r, f"?ref={self.ib.code}")
        self.client.logout()
        # a new user joins through the link
        self.client.post(reverse("register"), {"first_name": "Noah", "last_name": "P", "email": "noah@x.io", "referral_code": self.ib.code,
                                               "dial_code": "+91", "phone": "9822222222", "country": "India", "date_of_birth": "1990-01-01",
                                               "accept_terms": "on", "password1": "Very-strong-pass-123", "password2": "Very-strong-pass-123"})
        noah = Client.objects.get(user__email="noah@x.io")
        self.assertEqual(noah.referred_by, self.ib)
        noah.kyc_status = "approved"
        noah.save()
        account, _ = open_account(noah, self.mapping, self.lev, "live", actor=self.staff)
        self.assertEqual((account.group, _FAKE_ACCOUNTS[account.login]["group"]), (option.group, option.group.name))
        demo_mapping = GroupMapping.objects.create(group=MT5Group.objects.create(name=BS.join(["demo", "CRM", "D"]), currency="USD", permissions_flags=2),
                                                   kind="demo", open_for_new_accounts=True)
        demo, _ = open_account(noah, demo_mapping, self.lev, "demo", actor=self.staff)
        self.assertEqual(demo.group, demo_mapping.group)                                     # practice accounts are not moved
        # a closed trade of 3 lots: 21 from the spread, plus the plan's 2 per lot
        _FAKE_ACCOUNTS[account.login]["deals"].append(DealInfo(ticket=8001, time=int(time.time()), action=0, entry=1, symbol="EURUSD",
                                                                volume_lots=3.0, price=1, profit=0, swap=0, commission=0, comment=""))
        run_commissions(days=2, payout=False, actor=self.staff)
        run_commissions(days=2, payout=False, actor=self.staff)                              # never counted twice
        got = {c.kind: c.amount for c in IBCommission.objects.filter(ib=self.ib, source_client=noah)}
        self.assertEqual(got, {"spread": Decimal("21.00"), "lot": Decimal("6.00")})
        self.client.force_login(self.partner.user)
        r = self.client.get(reverse("partner_home"))
        self.assertContains(r, "Noah")
        self.assertContains(r, "Spread share")

    def test_clients_who_did_not_use_the_link_are_not_affected(self):
        self._add_option()
        self.ib.spread_option = IBSpreadOption.objects.get()
        self.ib.save()
        u = get_user_model().objects.create_user("omar", password="p" * 12, first_name="Omar", email="o@x.io")
        other = Client.objects.create(user=u, country="AE", kyc_status="approved")
        account, _ = open_account(other, self.mapping, self.lev, "live", actor=self.staff)
        self.assertEqual(account.group, self.mapping.group)
        self.client.force_login(other.user)
        self.assertNotEqual(self.client.get(reverse("ib_spreads")).status_code, 200)         # clients cannot manage spreads

    def test_a_sub_ib_picks_a_spread_and_gets_its_share_while_the_upline_still_earns_the_lot_difference(self):
        self._add_option()
        option = IBSpreadOption.objects.get()
        u = get_user_model().objects.create_user("sub", password="p" * 12, first_name="Sub", email="sub@x.io")
        sub_client = Client.objects.create(user=u, country="AE", kyc_status="approved")
        sub_acc, _ = open_account(sub_client, self.mapping, self.lev, "live", actor=self.staff)
        sub = IBProfile.objects.create(client=sub_client, code="SUB1", status="active", parent=self.ib,
                                       plan=IBPlan.objects.create(name="Sub plan", per_lot=Decimal("1.5"), owner_ib=None), payout_account=sub_acc)
        self.ib.spread_option = option                    # the parent has this markup, so the sub-IB may have it too, not more
        self.ib.save(update_fields=["spread_option"])
        self.client.force_login(sub_client.user)
        self.assertContains(self.client.post(reverse("partner_home"), {"action": "spread", "spread": option.pk}, follow=True), "Spread saved")
        self.assertContains(self.client.get(reverse("partner_home")), "Your spread")                 # inside the client portal
        trader_user = get_user_model().objects.create_user("tom", password="p" * 12, first_name="Tom", email="tom@x.io")
        tom = Client.objects.create(user=trader_user, country="AE", kyc_status="approved")
        from ib.services import assign_client
        assign_client(tom, sub, actor=self.staff)
        tom = Client.objects.get(pk=tom.pk)                                                           # as the next page load would see it
        acc, _ = open_account(tom, self.mapping, self.lev, "live", actor=self.staff)
        self.assertEqual(acc.group, option.group)                                                      # opened in the sub-IB's spread group
        _FAKE_ACCOUNTS[acc.login]["deals"].append(DealInfo(ticket=8100, time=int(time.time()), action=0, entry=1, symbol="EURUSD",
                                                          volume_lots=2.0, price=1, profit=0, swap=0, commission=0, comment=""))
        run_commissions(days=2, payout=False, actor=self.staff)
        mine = {c.kind: c.amount for c in IBCommission.objects.filter(ib=sub, source_client=tom)}
        self.assertEqual(mine, {"spread": Decimal("14.00"), "lot": Decimal("3.00")})                  # 2 lots x 7 spread, 2 x 1.5 own rate
        above = {c.kind: c.amount for c in IBCommission.objects.filter(ib=self.ib, source_client=tom)}
        self.assertEqual(above, {"override": Decimal("1.00")})                                         # 2 x (2.0 - 1.5) difference


@override_settings(CRM_MT5_FAKE="1")
class SpreadChangeMovesAccountsTests(TestCase):
    setUp = IBSpreadTests.setUp                           # the spread tests' set-up, not their tests (they run once, above)
    _add_option = IBSpreadTests._add_option

    """When the partner changes spread, all their clients' live accounts move to the new one (open trades wait)."""

    def test_existing_accounts_follow_a_spread_change(self):
        from ib.services import apply_all_spreads
        from mt5.manager_service import _FAKE_POSITIONS, PositionInfo
        self._add_option()
        self._add_option(name="Wide +20", markup_points="20", usd_per_lot="12", new_name=BS.join(["real", "IB", "Spread-20"]))
        first, second = IBSpreadOption.objects.order_by("pk")
        self.client.force_login(self.partner.user)
        self.client.post(reverse("partner_home"), {"action": "spread", "spread": first.pk})
        self.ib.refresh_from_db()                         # the clients below must see the partner as saved, with the first spread
        clients = []
        for name in ("noah", "omar", "pia"):
            u = get_user_model().objects.create_user(name, password="p" * 12, email=f"{name}@x.io", first_name=name.title())
            c = Client.objects.create(user=u, country="AE", kyc_status="approved", referred_by=self.ib)
            clients.append(c)
        noah_acc, _ = open_account(clients[0], self.mapping, self.lev, "live", actor=self.staff)            # opens in the first spread
        omar_acc, _ = open_account(clients[1], self.mapping, self.lev, "live", actor=self.staff)
        self.assertEqual((noah_acc.group, omar_acc.group), (first.group, first.group))
        pia_acc = TradingAccount.objects.create(client=clients[2], login=880077, group=self.mapping.group, kind="live", leverage=100, backend="fake")
        _FAKE_ACCOUNTS[880077] = {"name": "Pia", "email": "", "group": self.mapping.group.name, "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []}
        _FAKE_POSITIONS[omar_acc.login] = [PositionInfo(ticket=9, symbol="EURUSD", side="buy", volume_lots=1.0, price_open=1.1, price_current=1.1,
                                                        profit=0.0, swap=0.0, opened_at=0, login=omar_acc.login)]
        self.addCleanup(_FAKE_POSITIONS.pop, omar_acc.login, None)
        self.addCleanup(_FAKE_ACCOUNTS.pop, 880077, None)
        r = self.client.post(reverse("partner_home"), {"action": "spread", "spread": second.pk}, follow=True)
        self.assertContains(r, "2 live account(s) of your clients now use it")
        self.assertContains(r, "1 have open trades and will move to it automatically")
        for acc in (noah_acc, omar_acc, pia_acc):
            acc.refresh_from_db()
        self.assertEqual(noah_acc.group, second.group)                                   # moved, on MT5 too
        self.assertEqual(_FAKE_ACCOUNTS[noah_acc.login]["group"], second.group.name)
        self.assertEqual(omar_acc.group, first.group)                                    # open trade: waits
        self.assertEqual(pia_acc.group, second.group)                                    # every live account of the IB's clients moves
        _FAKE_POSITIONS.pop(omar_acc.login)                                             # the trade is closed
        self.assertIn("1 account(s) moved", apply_all_spreads())                        # the five-minute job moves it
        omar_acc.refresh_from_db()
        self.assertEqual(omar_acc.group, second.group)
