from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, _FAKE_POSITIONS, FakeManagerService
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading.copier import run_once
from trading.models import Contest, ContestEntry, CopyEvent, PammFund, Strategy, Subscription
from trading.services import follow, invest, join_contest, redeem, refresh_contest, settle_fees


@override_settings(CRM_MT5_FAKE="1")
class TradingBase(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.a = self._client("alice", 1000)
        self.b = self._client("bob", 500)

    def _client(self, name, deposit):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal(deposit), method="bank", reference="", note="", actor=self.staff)
        c.acc = acc
        return c

    def tearDown(self):
        _FAKE_POSITIONS.clear()


class ContestTests(TradingBase):
    def test_join_and_rank(self):
        c = Contest.objects.create(name="Dec Cup", starts_at=timezone.now() - timezone.timedelta(days=1), ends_at=timezone.now() + timezone.timedelta(days=10), status="open")
        join_contest(c, self.a, self.a.acc, nickname="Ace")
        join_contest(c, self.b, self.b.acc)
        # bob makes money, alice deposits more (which must not count as return)
        _FAKE_ACCOUNTS[self.b.acc.login]["balance"] += 50
        staff_post_transaction(self.a.acc, "deposit", Decimal("500"), method="bank", reference="", note="", actor=self.staff)
        refresh_contest(c)
        rows = list(c.leaderboard())
        self.assertEqual(rows[0].client, self.b)
        self.assertEqual(rows[0].last_return_pct, 10.0)
        self.assertEqual(rows[1].last_return_pct, 0.0)
        c.refresh_from_db()
        self.assertEqual(c.status, "running")
        self.client.login(username="alice", password="p" * 12)
        self.assertContains(self.client.get(reverse("client_contests")), "Dec Cup")
        self.assertEqual(self.client.get(reverse("password_change")).status_code, 200)
        r = self.client.get(reverse("client_leaderboard", args=[c.pk]))
        self.assertContains(r, "Ace")
        self.assertContains(r, "Bob")
        self.assertNotContains(r, "alice@x.io")
        with self.assertRaises(Exception):
            join_contest(c, self.a, self.a.acc)


class CopyTradingTests(TradingBase):
    def test_follow_copy_and_fee(self):
        s = Strategy.objects.create(client=self.a, account=self.a.acc, name="Alpha", status="active", performance_fee_pct=Decimal("20"))
        sub = follow(s, self.b, self.b.acc, mode="equity", ratio=Decimal("1"), max_lot=Decimal("5"))
        svc = FakeManagerService()
        ticket = svc.open_position(self.a.acc.login, "EURUSD", "buy", 1.0, "master")
        r = run_once(execute=False)
        self.assertTrue(r["dry_run"])
        ev = CopyEvent.objects.get(action="open")
        self.assertFalse(ev.executed)
        self.assertEqual(ev.follower_lots, 0.5)  # 500 / 1000 equity
        # live (fake backend) execution: new master trade is mirrored, then closed
        ticket2 = svc.open_position(self.a.acc.login, "GBPUSD", "sell", 2.0, "master")
        r = run_once(execute=True)
        self.assertEqual(r["opened"], 1)
        follower_pos = _FAKE_POSITIONS[self.b.acc.login]
        self.assertEqual((follower_pos[0].symbol, follower_pos[0].side, follower_pos[0].volume_lots), ("GBPUSD", "sell", 1.0))
        follower_pos[0].profit = 40.0  # follower is in profit
        svc.close_position(self.a.acc.login, ticket2, "master close")
        r = run_once(execute=True)
        self.assertEqual(r["closed"], 1)
        self.assertEqual(_FAKE_POSITIONS[self.b.acc.login], [])
        # fee settlement: 20% of 40 = 8 moves from bob to alice
        res = settle_fees(actor=self.staff)
        st = [x for x in res if x.subscription == sub][0]
        self.assertTrue(st.ok)
        self.assertEqual((st.net_profit, st.fee), (Decimal("40.00"), Decimal("8.00")))
        self.a.acc.refresh_from_db(); self.b.acc.refresh_from_db()
        self.assertEqual(self.a.acc.last_balance, 1008.0)
        self.assertEqual(self.b.acc.last_balance, 532.0)
        # pages
        self.client.login(username="bob", password="p" * 12)
        self.assertContains(self.client.get(reverse("client_strategies")), "Alpha")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_strategies")), "Turn copying on")
        self.client.post(reverse("staff_strategies"), {"action": "copying_on"})
        self.assertContains(self.client.get(reverse("staff_strategies")), "Turn copying off")

    def test_cannot_follow_self_or_double(self):
        s = Strategy.objects.create(client=self.a, account=self.a.acc, name="Alpha", status="active")
        with self.assertRaises(Exception):
            follow(s, self.a, self.a.acc, mode="ratio", ratio=Decimal("1"), max_lot=Decimal("1"))


class PammTests(TradingBase):
    def test_invest_and_redeem_with_fee(self):
        fund = PammFund.objects.create(manager=self.a, master_account=self.a.acc, name="Growth", status="open", performance_fee_pct=Decimal("20"))
        inv = invest(fund, self.b, self.b.acc, Decimal("200"))
        self.assertEqual(inv.units, Decimal("200.000000"))  # NAV 1.0 at start (equity 1000 / no units -> 1.0)
        self.a.acc.refresh_from_db(); self.b.acc.refresh_from_db()
        self.assertEqual((self.a.acc.last_balance, self.b.acc.last_balance), (1200.0, 300.0))
        fund.refresh_from_db()
        # the manager's own 1000 became 1000 units at NAV 1.0 when the first investor came in, so the investor holds 200 of 1200 units
        self.assertEqual(fund.total_units, Decimal("1200.000000"))
        # fund equity grows 10%: 1200 -> 1320, NAV 1.1; the investor's 200 units are worth 220, profit 20, fee 20% = 4
        _FAKE_ACCOUNTS[self.a.acc.login]["balance"] = 1320.0
        inv = redeem(inv, actor=self.staff)
        inv.refresh_from_db()
        self.assertEqual(inv.status, "redeemed")
        self.assertEqual((inv.redeemed_amount, inv.redeemed_fee), (Decimal("216.00"), Decimal("4.00")))
        self.b.acc.refresh_from_db()
        self.assertAlmostEqual(self.b.acc.last_balance, 300.0 + float(inv.redeemed_amount), places=2)
        self.client.login(username="bob", password="p" * 12)
        self.assertContains(self.client.get(reverse("client_pamm")), "Growth")
