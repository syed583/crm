"""Competition terms: entry fee, capacity, one entry per client, min trades, drawdown disqualification, ranking and automatic prizes."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.services import AccountRuleError, open_account, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading.models import Contest
from trading.services import join_contest, pay_prizes, refresh_contest


@override_settings(CRM_MT5_FAKE="1")
class ContestTermsTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.a, self.b, self.c = (self._client(n, 1000) for n in ("ann", "ben", "cid"))
        self.contest = Contest.objects.create(name="Gold Cup", starts_at=timezone.now() - timezone.timedelta(days=1), ends_at=timezone.now() + timezone.timedelta(days=5),
                                              status="open", entry_fee=Decimal("50"), max_participants=2, min_trades=1, max_drawdown_pct=Decimal("30"),
                                              prize_amounts="100,40", prize_form="bonus", prize_text="1st 100, 2nd 40")

    def _client(self, name, deposit):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved", reward_to="mt5")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal(deposit), method="bank", reference="", note="", actor=self.staff)
        c.acc = acc
        return c

    def _trade(self, acc, profit):
        _FAKE_ACCOUNTS[acc.login]["deals"].append(DealInfo(ticket=int(time.time() * 1000) % 10**9 + acc.login, time=int(time.time()), action=0, entry=1,
                                                           symbol="EURUSD", volume_lots=1.0, price=1, profit=profit, swap=0, commission=0, comment=""))
        _FAKE_ACCOUNTS[acc.login]["balance"] += profit

    def test_fee_capacity_qualification_and_prizes(self):
        ea = join_contest(self.contest, self.a, self.a.acc)
        self.a.acc.refresh_from_db()
        self.assertEqual((self.a.acc.last_balance, ea.start_equity), (950.0, 950.0))      # entry fee taken, start equity after the fee
        self.assertIsNotNone(ea.entry_fee_tx)
        with self.assertRaises(AccountRuleError):
            join_contest(self.contest, self.a, self.a.acc)                                 # one entry per client
        eb = join_contest(self.contest, self.b, self.b.acc)
        with self.assertRaises(AccountRuleError):
            join_contest(self.contest, self.c, self.c.acc)                                 # full
        # ann trades and wins; ben has no trades yet
        self._trade(self.a.acc, 95.0)
        refresh_contest(self.contest)
        ea.refresh_from_db(); eb.refresh_from_db()
        self.assertEqual((ea.trades, ea.last_profit, ea.last_return_pct, ea.rank), (1, 95.0, 10.0, 1))
        self.assertEqual((eb.trades, eb.rank, eb.qualified), (0, None, False))
        # ben loses 40%: disqualified even after trading
        self._trade(self.b.acc, -400.0)
        refresh_contest(self.contest)
        eb.refresh_from_db()
        self.assertTrue(eb.disqualified)
        self.assertIn("drawdown", eb.disqualify_reason)
        # the competition ends: prizes paid automatically to qualified places only
        self.contest.ends_at = timezone.now() - timezone.timedelta(minutes=1)
        self.contest.save(update_fields=["ends_at"])
        refresh_contest(self.contest)
        self.contest.refresh_from_db()
        ea.refresh_from_db(); eb.refresh_from_db()
        self.assertEqual(self.contest.status, "finished")
        self.assertIsNotNone(self.contest.prizes_paid_at)
        self.assertEqual((ea.prize_amount, eb.prize_amount), (Decimal("100"), None))
        self.a.acc.refresh_from_db()
        self.assertEqual(self.a.acc.last_balance, 950.0 + 95.0 + 100.0)
        self.assertEqual(pay_prizes(self.contest), [])                                      # never twice
        # pages
        self.client.force_login(self.a.user)
        r = self.client.get(reverse("client_contests"))
        self.assertContains(r, "Entry fee")
        self.assertContains(r, "Prize 100")
        r = self.client.get(reverse("client_leaderboard", args=[self.contest.pk]))
        self.assertContains(r, "disqualified")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_contests")), "paid")
        self.assertEqual(self.client.get(reverse("contest_settings")).status_code, 200)
