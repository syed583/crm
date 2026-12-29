"""Copy trading terms: capacity, drawdown stop, commission on profit only, broker share, staff editor."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.services import AccountRuleError, open_account, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import FakeManagerService, _FAKE_ACCOUNTS, _FAKE_POSITIONS
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading.copier import run_once
from trading.models import Strategy, Subscription
from trading.services import follow, settle_fees


@override_settings(CRM_MT5_FAKE="1")
class CopyTermsTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.master = self._client("master", 1000)
        self.f1 = self._client("fone", 500)
        self.f2 = self._client("ftwo", 500)
        self.s = Strategy.objects.create(client=self.master, account=self.master.acc, name="Alpha", status="active", performance_fee_pct=Decimal("20"),
                                         broker_share_pct=Decimal("25"), max_followers=1)

    def _client(self, name, deposit):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal(deposit), method="bank", reference="", note="", actor=self.staff)
        c.acc = acc
        return c

    def test_capacity_and_drawdown_stop(self):
        sub = follow(self.s, self.f1, self.f1.acc, mode="equity", ratio=Decimal("1"), max_lot=Decimal("5"), max_drawdown_pct=Decimal("10"))
        self.assertEqual((sub.start_equity, sub.peak_equity), (500.0, 500.0))
        with self.assertRaises(AccountRuleError):
            follow(self.s, self.f2, self.f2.acc, mode="equity", ratio=Decimal("1"), max_lot=Decimal("5"))   # capacity 1
        # equity rises to 600 then falls to 530 (-11.7% from the peak): copying stops
        _FAKE_ACCOUNTS[self.f1.acc.login]["balance"] = 600.0
        run_once(execute=False)
        sub.refresh_from_db()
        self.assertEqual((sub.peak_equity, sub.status), (600.0, "active"))
        _FAKE_ACCOUNTS[self.f1.acc.login]["balance"] = 530.0
        r = run_once(execute=False)                      # dry run: reported, not applied
        sub.refresh_from_db()
        self.assertEqual((r.get("would_stop"), sub.status), (1, "active"))
        r = run_once(execute=True)
        sub.refresh_from_db()
        self.assertEqual((r["stopped"], sub.status), (1, "stopped"))
        self.assertIn("drawdown", sub.stop_reason)
        # the seat is free again
        follow(self.s, self.f2, self.f2.acc, mode="equity", ratio=Decimal("1"), max_lot=Decimal("5"))

    def test_commission_only_on_profit_after_losses(self):
        sub = follow(self.s, self.f1, self.f1.acc, mode="ratio", ratio=Decimal("1"), max_lot=Decimal("5"))
        sub.started_at = timezone.now() - timezone.timedelta(days=30)
        sub.save(update_fields=["started_at"])
        svc = FakeManagerService()
        # one copied trade of 1 lot that loses 40
        t = svc.open_position(self.master.acc.login, "EURUSD", "buy", 1.0, "m")
        run_once(execute=True)
        _FAKE_POSITIONS[self.f1.acc.login][0].profit = -40.0
        svc.close_position(self.master.acc.login, t, "m")
        run_once(execute=True)
        res = [x for x in settle_fees(actor=self.staff) if x.subscription == sub][0]
        # a loss: nothing is charged at all, and it is carried forward
        self.assertEqual((res.net_profit, res.fee, res.broker_fee), (Decimal("-40.00"), Decimal("0"), Decimal("0")))
        sub.refresh_from_db()
        self.assertEqual(sub.carried_loss, Decimal("40.00"))
        self.master.acc.refresh_from_db()
        self.assertEqual(self.master.acc.last_balance, 1000.0)
        # next period: +100 profit; only 60 above the carried loss is charged at 20% = 12
        t2 = svc.open_position(self.master.acc.login, "GBPUSD", "sell", 1.0, "m")
        run_once(execute=True)
        _FAKE_POSITIONS[self.f1.acc.login][0].profit = 100.0
        svc.close_position(self.master.acc.login, t2, "m")
        run_once(execute=True)
        res = [x for x in settle_fees(actor=self.staff) if x.subscription == sub][0]
        self.assertEqual((res.net_profit, res.fee, res.broker_fee), (Decimal("100.00"), Decimal("12.00"), Decimal("3.00")))
        self.master.acc.refresh_from_db()
        self.assertEqual(self.master.acc.last_balance, 1009.0)       # 12 commission minus the broker's 3
        sub.refresh_from_db()
        self.assertEqual(sub.carried_loss, Decimal("0"))

    def test_staff_terms_editor_and_client_terms(self):
        self.client.force_login(self.staff)
        r = self.client.post(reverse("staff_strategies"), {"strategy_id": self.s.pk, "action": "terms", "fee": "25",
                                                           "min_follow_equity": "200", "max_followers": "50", "broker_share_pct": "30", "risk_level": "high",
                                                           "public": "on", "terms": "Weekly settlement"}, follow=True)
        self.assertContains(r, "terms saved")
        self.s.refresh_from_db()
        self.assertEqual((self.s.performance_fee_pct, self.s.max_followers, self.s.risk_level, self.s.broker_share_pct, self.s.terms),
                         (Decimal("25"), 50, "high", Decimal("30"), "Weekly settlement"))
        self.client.force_login(self.f1.user)
        r = self.client.get(reverse("client_strategies"))
        self.assertContains(r, "Weekly settlement")
        self.assertContains(r, "High risk")
        self.assertContains(r, "Stop if equity falls")

    def test_client_names_the_commission_within_limits(self):
        self.client.force_login(self.f1.user)
        data = {"action": "create", "account_id": self.f1.acc.pk, "name": "Mine", "fee": "150"}
        self.assertContains(self.client.post(reverse("client_strategies"), data, follow=True), "between 0 and 100")
        self.assertFalse(Strategy.objects.filter(name="Mine").exists())
        self.client.post(reverse("client_strategies"), {**data, "fee": "35"})
        self.assertEqual((Strategy.objects.get(name="Mine").performance_fee_pct, Strategy.objects.get(name="Mine").status), (Decimal("35"), "pending"))
        self.assertContains(self.client.get(reverse("client_strategies")), "Contact us")


@override_settings(CRM_MT5_FAKE="1")
class StaffTraderListTests(CopyTermsTests):
    """The admin Copy trading page lists every trader like the client page (profit, return, drawdown, win rate, chart)."""

    def test_trader_rows_show_figures_and_chart(self):
        self.s.stat_total_profit, self.s.stat_avg_daily, self.s.stat_return_total = 1234.5, 10.0, 12.0
        self.s.stat_max_dd, self.s.stat_win_rate, self.s.stat_trades_90d = 5.5, 60.0, 20
        self.s.stat_curve = [0, 2, 1, 4, 6]
        self.s.save()
        self.client.force_login(self.staff)
        page = self.client.get(reverse("staff_strategies"))
        self.assertContains(page, "Social Traders")
        self.assertContains(page, "+1234.50 USD")
        self.assertContains(page, "+12.00%")
        self.assertContains(page, "5.50%")
        self.assertContains(page, "<svg viewBox=\"0 0 400 90\"")
        self.assertContains(page, 'id="strategy-%d"' % self.s.pk)      # the terms card the row links to
        self.assertContains(page, "Save terms")                         # approval and terms still there
