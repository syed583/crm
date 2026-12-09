"""The Social / Copy Trading page: each trader's figures (closed trades only), rank, chart, and the Unlock and View buttons."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import open_account
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import AccountState, DealInfo, _FAKE_ACCOUNTS
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading.models import Strategy
from trading.services import refresh_strategy_stats, strategy_figures

NOW = 1_800_000_000
DAY = 86400


def deal(days_ago, profit, *, action=1, entry=1, symbol="EURUSD", ticket=1, swap=0.0, commission=0.0, now=NOW):
    return DealInfo(ticket=ticket, time=now - int(days_ago * DAY), action=action, entry=entry, symbol=symbol, volume_lots=1.0, price=1.1, profit=profit, swap=swap, commission=commission, comment="")


class FiguresTests(SimpleTestCase):
    def test_only_closed_trades_count_and_deposits_do_not_make_profit(self):
        deals = [deal(60, 100, ticket=2), deal(50, -40, ticket=3, commission=-2), deal(20, 60, symbol="XAUUSD", ticket=4), deal(5, 30, symbol="XAUUSD", ticket=5),
                 deal(3, 500, action=2, entry=0, symbol="", ticket=6)]                    # a deposit
        state = AccountState(balance=1648.0, equity=1648.0, credit=0.0, margin=0.0, margin_free=1648.0)    # 1000 at the start + 100 - 42 + 60 + 30 + 500 deposited
        f = strategy_figures(deals, state, registered=NOW - 200 * DAY, now=NOW)
        self.assertEqual((f["total_profit"], f["trades_90d"], f["win_rate"]), (148.0, 4, 75.0))
        self.assertEqual(f["return_total"], round(100 * 148 / 1000, 2))                   # on the 1000 the account held at the start
        self.assertEqual(f["markets"], "Forex, Metals")
        self.assertEqual(f["curve"][0], 0.0)
        self.assertEqual(len(f["curve"]), 5)
        self.assertAlmostEqual(f["max_dd"], round(42 / 1100 * 100, 2), places=2)          # the fall after the losing trade, from the peak
        self.assertEqual(f["trades_30d"], 2)

    def test_a_young_account_shows_no_return_and_a_big_curve_is_cut_down(self):
        state = AccountState(balance=1100.0, equity=1100.0, credit=0.0, margin=0.0, margin_free=1100.0)
        young = strategy_figures([deal(2, 100)], state, registered=NOW - 3 * DAY, now=NOW)
        self.assertIsNone(young["return_total"])
        many = strategy_figures([deal(80 - i * 0.5, 1.0, ticket=i) for i in range(100)], AccountState(balance=1100.0, equity=1100.0, credit=0.0, margin=0.0, margin_free=1100.0),
                                registered=0, now=NOW)
        self.assertEqual(len(many["curve"]), 30)
        self.assertEqual(many["trades_90d"], 100)

    def test_no_trades_gives_zeros_not_errors(self):
        f = strategy_figures([], AccountState(balance=500.0, equity=500.0, credit=0.0, margin=0.0, margin_free=500.0), registered=0, now=NOW)
        self.assertEqual((f["total_profit"], f["win_rate"], f["max_dd"], f["return_total"], f["trades_90d"]), (0.0, 0.0, 0.0, None, 0))


@override_settings(CRM_MT5_FAKE="1")
class PageTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.saved = dict(_FAKE_ACCOUNTS)
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(self.saved)))
        self.ash = self.person("ash", "Aishwarya", "Sharma", trades=12, kyc="approved")
        self.bo = self.person("bo", "Bo", "Lee", trades=3, kyc="pending")
        self.dee = self.person("dee", "Dee", "Doe", trades=0)
        self.viewer = self.person("viewer", "Vi", "Ewer", trades=0, strategy=False)

    def person(self, username, first, last, *, trades, kyc="approved", strategy=True):
        user = get_user_model().objects.create_user(username, password="p" * 12, first_name=first, last_name=last, email=f"{username}@x.io")
        c = Client.objects.create(user=user, country="AE", kyc_status="approved")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        Client.objects.filter(pk=c.pk).update(kyc_status=kyc)
        c.refresh_from_db()
        _FAKE_ACCOUNTS[acc.login]["balance"] = 1000.0 + 20.0 * trades
        _FAKE_ACCOUNTS[acc.login]["deals"] = [deal(60 - i * 4, 20.0, ticket=acc.login * 100 + i, now=int(time.time())) for i in range(trades)]
        c.acc = acc
        if strategy:
            c.strategy = Strategy.objects.create(client=c, account=acc, name=f"{first} strategy", status="active", risk_level="low", style="swing", terms="Weekly settlement")
        return c

    def test_the_page_shows_each_trader_like_a_card_with_rank_only_for_those_with_enough_trades(self):
        refresh_strategy_stats()
        a, b = Strategy.objects.get(client=self.ash), Strategy.objects.get(client=self.bo)
        self.assertEqual((a.stat_trades_90d, a.ranked, b.ranked), (12, True, False))
        self.client.force_login(self.viewer.user)
        page = self.client.get(reverse("client_strategies"))
        for text in ("Social / Copy Trading", "Become a Social Trader", "Aishwarya S.", "Low risk", "Swing Trader", "Total profit", "Avg daily profit",
                     "Return (total)", "Max drawdown", "Win rate", "Unlock", "View", "Weekly settlement", "Contact us", "Not enough trades yet"):
            self.assertContains(page, text)
        cards = page.context["strategies"]
        self.assertEqual([c.client_id for c in cards], [self.ash.pk, self.bo.pk, self.dee.pk])   # the ranked trader first, then the rest by name
        self.assertEqual((cards[0].rank, hasattr(cards[1], "rank")), (1, False))
        self.assertNotContains(page, "Sharma")                                             # the full last name is not shown

    def test_view_opens_the_trader_page_and_only_listed_strategies_can_be_opened(self):
        refresh_strategy_stats()
        self.client.force_login(self.viewer.user)
        s = Strategy.objects.get(client=self.ash)
        r = self.client.get(reverse("client_strategy", args=[s.pk]))
        self.assertContains(r, "Aishwarya strategy")
        self.assertContains(r, "Return over the last 90 days")
        self.assertContains(r, "Unlock and copy")
        s.status = "pending"
        s.save()
        self.assertEqual(self.client.get(reverse("client_strategy", args=[s.pk])).status_code, 404)

    def test_own_and_copied_strategies_have_no_unlock_and_following_still_works_from_the_page(self):
        refresh_strategy_stats()
        self.client.force_login(self.ash.user)
        self.assertContains(self.client.get(reverse("client_strategies")), "Your strategy")
        self.client.force_login(self.viewer.user)
        s = Strategy.objects.get(client=self.bo)
        r = self.client.post(reverse("client_strategies"), {"action": "follow", "strategy_id": s.pk, "account_id": self.viewer.acc.pk, "mode": "equity", "ratio": "1", "max_lot": "5", "max_drawdown": "20"}, follow=True)
        self.assertContains(r, "now copies")
        self.assertContains(self.client.get(reverse("client_strategies")), "Copying")

    def test_the_become_form_keeps_the_display_name_and_style(self):
        self.client.force_login(self.viewer.user)
        self.client.post(reverse("client_strategies"), {"action": "create", "account_id": self.viewer.acc.pk, "name": "Mine", "fee": "20", "display_name": "Vi Trades", "style": "scalper"})
        s = Strategy.objects.get(name="Mine")
        self.assertEqual((s.trader_name, s.style_label, s.status), ("Vi Trades", "Scalper", "pending"))
