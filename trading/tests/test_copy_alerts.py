"""The whole copy trading story through the pages: apply, approve, follow, trade, commission, and who is told what."""

from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse

from clients.models import AuditLog
from core.models import Setting
from core.notifications import client_unread, page
from core.telegram import CLIENT_EVENTS
from mt5.manager_service import FakeManagerService, ManagerServiceError, _FAKE_ACCOUNTS
from trading.copier import run_once
from trading.models import Strategy, Subscription
from trading.services import settle_fees
from trading.tests.test_fee_safety import Base


@override_settings(CRM_MT5_FAKE="1")
class CopyStoryTests(Base):
    def told(self, client, action="copy_notice"):
        return [e.detail for e in AuditLog.objects.filter(client=client, action=action).order_by("id")]

    def staff_titles(self):
        return [r["title"] for r in page(self.staff, "trading")["rows"]]

    def as_user(self, user):
        self.client.force_login(user)

    def apply_and_approve(self, fee="30"):
        self.as_user(self.leader.user)
        self.client.post(reverse("client_strategies"), {"action": "create", "account_id": self.leader.acc.pk, "name": "Alpha", "fee": fee,
                                                        "min_follow_equity": "100", "risk_level": "medium"})
        s = Strategy.objects.get()
        self.as_user(self.staff)
        self.client.post(reverse("staff_strategies"), {"action": "approve", "strategy_id": s.pk})
        s.refresh_from_db()
        return s

    def follow(self, s):
        self.as_user(self.other.user)
        self.client.post(reverse("client_strategies"), {"action": "follow", "strategy_id": s.pk, "account_id": self.other.acc.pk,
                                                        "mode": "ratio", "ratio": "1", "max_lot": "5", "max_drawdown": "0"})

    def test_apply_approve_follow_trade_commission_and_alerts(self):
        self.as_user(self.leader.user)
        first = self.client.get(reverse("client_strategies"))
        self.assertContains(first, '<dialog id="become"')
        s = self.apply_and_approve(fee="30")
        self.assertEqual((s.status, s.performance_fee_pct), ("active", Decimal("30")))
        self.assertIn("A client wants to be a social trader", self.staff_titles())
        self.assertEqual(len(self.told(self.leader)), 2)                       # received, then approved
        self.assertIn("approved and listed", self.told(self.leader)[-1])

        self.as_user(self.other.user)
        listed = self.client.get(reverse("client_strategies"))
        self.assertContains(listed, "Alpha")
        self.assertContains(listed, "data-unlock")

        Setting.set("copier_on", "1")
        self.follow(s)
        self.assertEqual(Subscription.objects.get().status, "active")
        self.assertIn("You now copy Alpha", self.told(self.other)[-1])
        self.assertIn("A new follower", self.told(self.leader)[-1])
        self.assertIn("A client started copying a trader", self.staff_titles())

        svc = FakeManagerService()
        ticket = svc.open_position(self.leader.acc.login, "EURUSD", "buy", 1.0, "m")
        self.assertEqual(run_once()["opened"], 1)
        self.assertIn("Copied from Alpha: BUY 1 EURUSD.", self.told(self.other, "copy_trade"))
        from mt5.manager_service import _FAKE_POSITIONS
        held = _FAKE_POSITIONS[self.other.acc.login][0]
        _FAKE_POSITIONS[self.other.acc.login][0] = type(held)(**{**held.__dict__, "profit": 100.0})
        svc.close_position(self.leader.acc.login, ticket, "m")
        self.assertEqual(run_once()["closed"], 1)
        self.assertIn("Closed the trade copied from Alpha: EURUSD.", self.told(self.other, "copy_trade"))

        before = (_FAKE_ACCOUNTS[self.other.acc.login]["balance"], _FAKE_ACCOUNTS[self.leader.acc.login]["balance"])
        done = settle_fees(actor=self.staff)
        self.assertEqual([x.fee for x in done], [Decimal("30.00")])            # 30% of 100 profit
        after = (_FAKE_ACCOUNTS[self.other.acc.login]["balance"], _FAKE_ACCOUNTS[self.leader.acc.login]["balance"])
        self.assertEqual((round(before[0] - after[0], 2), round(after[1] - before[1], 2)), (30.0, 30.0))
        self.assertIn("commission of 30.00 USD", self.told(self.other)[-1])
        self.assertIn("received 30.00 USD", self.told(self.leader)[-1])

    def test_the_client_bell_shows_alerts_and_clears_when_read(self):
        s = self.apply_and_approve()
        self.follow(s)
        self.assertIn("copy_notice", CLIENT_EVENTS)                            # so the client bot sends them too
        self.assertGreater(client_unread(self.other, self.other.user), 0)
        self.as_user(self.other.user)
        self.assertContains(self.client.get(reverse("client_strategies")), 'class="bell-count"')
        seen = self.client.get(reverse("client_notifications"))
        self.assertContains(seen, "You now copy Alpha")
        self.assertContains(seen, "switched off")                              # copying was never turned on here
        self.assertEqual(client_unread(self.other, self.other.user), 0)
        self.assertNotContains(seen, "A new follower")                         # that one is the trader's
        self.as_user(self.staff)
        self.assertEqual(self.client.get(reverse("client_notifications")).status_code, 302)

    def test_a_failed_copy_tells_the_follower_and_the_admin(self):
        s = self.apply_and_approve()
        Setting.set("copier_on", "1")
        self.follow(s)
        FakeManagerService().open_position(self.leader.acc.login, "EURUSD", "buy", 1.0, "m")
        with mock.patch.object(FakeManagerService, "open_position", side_effect=ManagerServiceError("not enough money")):
            self.assertEqual(run_once()["errors"], 1)
            run_once()
        self.assertIn("could not be copied", self.told(self.other)[-1])
        failed = AuditLog.objects.filter(action="copy_trade_failed")
        self.assertEqual(failed.count(), 1)
        self.assertIn("not enough money", failed.get().detail)
        self.assertIn("A trade could not be copied or closed", self.staff_titles())

    def test_commission_change_pause_and_stop_are_told_once(self):
        s = self.apply_and_approve(fee="20")
        self.follow(s)
        self.as_user(self.staff)
        self.client.post(reverse("staff_strategies"), {"action": "terms", "strategy_id": s.pk, "fee": "25", "public": "on"})
        self.assertIn("now 25", self.told(self.other)[-1])
        self.assertIn("now 25", self.told(self.leader)[-1])
        self.client.post(reverse("staff_strategies"), {"action": "pause", "strategy_id": s.pk})
        self.assertIn("is paused", self.told(self.leader)[-1])
        sub = Subscription.objects.get()
        self.as_user(self.other.user)
        for _ in range(2):
            self.client.post(reverse("client_strategies"), {"action": "unfollow", "subscription_id": sub.pk})
        self.assertEqual(sum("You stopped copying" in t for t in self.told(self.other)), 1)

    def test_no_live_account_says_why_instead_of_an_empty_list(self):
        u = get_user_model().objects.create_user("new", password="p" * 12, first_name="New")
        from clients.models import Client
        Client.objects.create(user=u, country="AE")
        self.as_user(u)
        got = self.client.get(reverse("client_strategies"))
        self.assertContains(got, "You need a real trading account first")
        self.assertContains(got, "Verify your identity")
        self.assertNotContains(got, 'name="account_id"')

    def test_the_admin_is_warned_when_no_engine_is_running(self):
        self.as_user(self.staff)
        self.assertNotContains(self.client.get(reverse("staff_strategies")), "has not run")   # off: nothing to warn about
        Setting.set("copier_on", "1")
        self.assertContains(self.client.get(reverse("staff_strategies")), "has not run")
        run_once()
        self.assertNotContains(self.client.get(reverse("staff_strategies")), "has not run")
