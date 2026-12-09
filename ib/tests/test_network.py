"""The multi-level IB rules from the requirements document: differential pay, rate caps, depth, invitations, moves, reversals."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.services import AccountRuleError, open_account, staff_post_transaction
from clients.tests import make_owner
from core.models import Setting
from ib.models import IBAssignment, IBCommission, IBInvitation, IBPlan, IBProfile
from ib.services import (accept_invitation, assign_client, check_rates, differential_credits, invite_sub_ib, parse_rates, reverse_commission,
                         reverse_deal, run_commissions, set_parent)
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class NetworkTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.chain = []                                                    # root first: rates 10, 8, 5, 3 dollars per lot
        parent = None
        for name, rate in (("root", 10), ("one", 8), ("two", 5), ("direct", 3)):
            ib = self.ib(name, rate, parent)
            self.chain.append(ib)
            parent = ib
        self.root, self.one, self.two, self.direct = self.chain
        self.trader = self.person("trader")
        self.acc, _ = open_account(self.trader, self.m, self.lev, "live", actor=self.staff)
        assign_client(self.trader, self.direct, actor=self.staff, effective_from=timezone.now() - timezone.timedelta(days=30))

    def person(self, name):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        return Client.objects.create(user=u, country="AE", kyc_status="approved")

    def ib(self, name, rate, parent):
        c = self.person(name)
        plan = IBPlan.objects.create(name=f"plan {name}", per_lot=Decimal(rate), auto_payout=False)
        ib = IBProfile.objects.create(client=c, code=IBProfile.new_code(), status="active", plan=plan, parent=parent, can_invite=True)
        return ib

    def trade(self, ticket, lots=1.0, symbol="EURUSD", at=None):
        _FAKE_ACCOUNTS[self.acc.login]["deals"].append(DealInfo(ticket=ticket, time=int(at or time.time()), action=1, entry=1, symbol=symbol, volume_lots=lots,
                                                               price=1, profit=0, swap=0, commission=0, comment=""))

    def earned(self, ticket):
        return {c.ib.client.user.username: c.amount for c in IBCommission.objects.filter(reference__startswith=f"deal:{ticket}")}

    def test_chain_10_8_5_3_pays_2_3_2_3(self):
        self.trade(1)
        run_commissions(days=2, payout=False)
        self.assertEqual(self.earned(1), {"direct": Decimal("3.00"), "two": Decimal("2.00"), "one": Decimal("3.00"), "root": Decimal("2.00")})
        self.assertEqual(sum(self.earned(1).values()), Decimal("10.00"))
        run_commissions(days=2, payout=False)                                  # the same deal seen again pays nothing more
        self.assertEqual(IBCommission.objects.filter(reference__startswith="deal:1").count(), 4)

    def test_credits_can_never_exceed_the_top_rate_even_with_bad_rates(self):
        self.two.plan.per_lot = Decimal("9")                                    # above its parent's 8: wrong, but must not overpay
        self.two.plan.save()
        credits = differential_credits([self.direct, self.two, self.one, self.root], "EURUSD", Decimal("1"))
        self.assertLessEqual(sum(a for _, a, _ in credits), Decimal("10.00"))

    def test_child_rate_above_parent_is_refused_and_nothing_is_written(self):
        before = IBInvitation.objects.count()
        with self.assertRaisesMessage(AccountRuleError, "cannot be above"):
            invite_sub_ib(self.root, name="New", email="n@x.io", country="AE", rates={"base": "11"}, created_by=self.root.client.user)
        self.assertEqual(IBInvitation.objects.count(), before)
        check_rates(self.one.plan, parse_rates({"base": "8", "@gold": "2"}))      # equal or lower is fine

    def test_only_allowed_active_ibs_invite_and_depth_is_limited(self):
        self.direct.can_invite = False
        self.direct.save()
        with self.assertRaisesMessage(AccountRuleError, "not allowed"):
            invite_sub_ib(self.direct, name="X", email="", country="", rates={"base": "1"}, created_by=None)
        self.client.force_login(self.direct.client.user)
        self.client.post(reverse("partner_home"), {"action": "invite", "name": "Nope", "rate_base": "1"})
        self.assertFalse(IBInvitation.objects.filter(name="Nope").exists())           # no invitation by a person without permission
        self.direct.can_invite = True
        self.direct.save()
        Setting.set("ib_max_depth", "4")                                          # root, one, two, direct is already 4 deep
        with self.assertRaisesMessage(AccountRuleError, "at most 4"):
            invite_sub_ib(self.direct, name="Deep", email="", country="", rates={"base": "1"}, created_by=None)
        Setting.set("ib_max_depth", "5")
        self.root.status = "suspended"
        self.root.save()
        with self.assertRaises(AccountRuleError):
            invite_sub_ib(self.root, name="Late", email="", country="", rates={"base": "1"}, created_by=None)

    def test_invitation_to_active_sub_ib_with_the_rates_offered(self):
        inv, token = invite_sub_ib(self.one, name="New Sub", email="", country="AE", rates={"base": "6", "@gold": "7"}, created_by=self.one.client.user)
        self.assertNotIn(token, inv.token_hash)
        page = self.client.get(reverse("partner_invite", args=[token]))
        self.assertContains(page, "invites New Sub")
        r = self.client.post(reverse("partner_invite", args=[token]), {"first_name": "New", "last_name": "Sub", "email": "newsub@x.io", "dial_code": "+91", "phone": "9811111111",
                                                                        "country": "India", "date_of_birth": "1990-01-01", "accept_terms": "on",
                                                                        "password1": "Very-strong-pass-123", "password2": "Very-strong-pass-123"}, follow=True)
        sub = IBProfile.objects.get(client__user__email="newsub@x.io")
        self.assertEqual((sub.parent, sub.status, sub.plan.per_lot, sub.depth), (self.one, "pending", Decimal("6.00"), 3))
        self.assertEqual(sub.plan.rates.get().per_lot, Decimal("7.00"))
        self.assertEqual(self.client.get(reverse("partner_invite", args=[token])).context["problem"], "This invitation is no longer valid.")   # one use
        from ib.services import approve_ib
        approve_ib(sub, plan=None, payout_account=None, actor=self.staff)
        self.assertEqual(sub.status, "active")

    def test_no_loops_and_moves_keep_history(self):
        with self.assertRaisesMessage(AccountRuleError, "under itself"):
            set_parent(self.root, self.direct, actor=self.staff)
        self.trade(10, at=time.time() - 3600)
        other = self.ib("other", 9, None)
        run_commissions(days=2, payout=False)
        self.assertIn("root", self.earned(10))
        set_parent(self.one, other, actor=self.staff, effective_from=timezone.now() - timezone.timedelta(minutes=10))     # the branch moves
        self.trade(11)
        run_commissions(days=2, payout=False)
        self.assertNotIn("root", self.earned(11))                                # new trades use the new path
        self.assertEqual(self.earned(11)["other"], Decimal("1.00"))
        self.assertIn("root", self.earned(10))                                   # the old trade keeps the old one
        self.assertEqual(IBCommission.objects.filter(reference__startswith="deal:10").count(), 4)

    def test_client_reassigned_from_a_later_date_keeps_old_trades(self):
        self.trade(20, at=time.time() - 7200)
        self.trade(21)
        assign_client(self.trader, self.root, actor=self.staff, effective_from=timezone.now() - timezone.timedelta(hours=1))
        run_commissions(days=2, payout=False)
        self.assertEqual(set(self.earned(20)), {"direct", "two", "one", "root"})         # before the move
        self.assertEqual(self.earned(21), {"root": Decimal("10.00")})                    # after the move: root's own full rate
        self.assertEqual(IBAssignment.objects.filter(client=self.trader).count(), 2)

    def test_reversal_is_a_linked_negative_entry_and_only_once(self):
        self.trade(30)
        run_commissions(days=2, payout=False)
        self.assertEqual(reverse_deal(30, reason="cancelled on MT5", actor=self.staff), 4)
        self.assertEqual(reverse_deal(30, reason="again", actor=self.staff), 0)
        from django.db.models import Sum
        self.assertEqual(IBCommission.objects.aggregate(s=Sum("amount"))["s"], Decimal("0.00"))
        rev = IBCommission.objects.filter(kind="reversal").first()
        self.assertEqual((rev.amount < 0, rev.reversal_of.kind in ("lot", "override")), (True, True))
        self.assertEqual(IBCommission.objects.filter(reference__startswith="deal:30").count(), 4)         # nothing deleted

    def test_hold_days_and_payout_from_available_only(self):
        from ib.services import pay_out
        self.trade(40)
        run_commissions(days=2, payout=False)
        Setting.set("ib_hold_days", "3")
        self.assertEqual(self.direct.available_total(), Decimal("0"))
        self.assertIsNone(pay_out(self.direct, actor=self.staff))
        IBCommission.objects.update(earned_at=timezone.now() - timezone.timedelta(days=4))
        self.assertEqual(self.direct.available_total(), Decimal("3.00"))

    def test_an_ib_sees_only_their_own_subtree(self):
        self.client.force_login(self.two.client.user)
        page = self.client.get(reverse("partner_home"))
        self.assertContains(page, self.direct.code)
        self.assertNotContains(page, self.root.code)
        stranger = self.ib("stranger", 4, None)
        self.client.force_login(stranger.client.user)
        self.assertNotContains(self.client.get(reverse("partner_home")), self.trader.user.first_name)

    def test_staff_pages(self):
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_ib_tree")), self.direct.code)
        self.assertContains(self.client.get(reverse("staff_ib_detail", args=[self.two.pk])), "Place in the network")
        self.assertEqual(self.client.post(reverse("ib_network"), {"depth": "6", "hold": "2"}).status_code, 302)
        self.assertEqual((Setting.get("ib_max_depth"), Setting.get("ib_hold_days")), ("6", "2"))
        self.client.post(reverse("staff_client_detail", args=[self.trader.pk]), {"action": "assign_ib", "ib": self.two.pk})
        self.trader.refresh_from_db()
        self.assertEqual(self.trader.referred_by, self.two)
        self.client.post(reverse("staff_ib_detail", args=[self.root.pk]), {"action": "toggle_invite"})
        self.root.refresh_from_db()
        self.assertFalse(self.root.can_invite)
