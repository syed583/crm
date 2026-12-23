"""Multi-level IBs: the IB link, the master's Approve / Reject, rates per account type (give down, keep the rest) and what the engine pays."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.services import open_account
from clients.tests import make_owner
from ib.models import IBCommission, IBPlan, IBProfile, IBTypeRate
from ib.services import assign_client, run_commissions
from ib.tests.test_referral_link import PASSWORD, signup
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class MultiLevel(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.master = self.make_ib("master", None, can_invite=True)
        self.sub = self.make_ib("sub", self.master, can_invite=False)
        IBTypeRate.objects.create(ib=self.master, mapping=self.m, per_lot=Decimal("8"))

    def make_ib(self, name, parent, can_invite):
        u = get_user_model().objects.create_user(name, password=PASSWORD, email=f"{name}@x.io", first_name=name.title())
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        plan = IBPlan.objects.create(name=f"plan {name}", per_lot=Decimal("0"), auto_payout=False)
        return IBProfile.objects.create(client=c, code=IBProfile.new_code(), status="active", plan=plan, parent=parent, can_invite=can_invite)

    def login(self, ib):
        self.client.force_login(ib.client.user)

    # ---- the engine

    def test_the_account_type_rate_decides_what_each_level_earns(self):
        IBTypeRate.objects.create(ib=self.sub, mapping=self.m, per_lot=Decimal("5"))
        trader = Client.objects.create(user=get_user_model().objects.create_user("trader", password=PASSWORD, email="t@x.io"), country="AE", kyc_status="approved")
        acc, _ = open_account(trader, self.m, self.lev, "live", actor=self.staff)
        assign_client(trader, self.sub, actor=self.staff, effective_from=timezone.now() - timezone.timedelta(days=30))
        _FAKE_ACCOUNTS[acc.login]["deals"].append(DealInfo(ticket=701, time=int(time.time()), action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=1, profit=0,
                                                          swap=0, commission=0, comment=""))
        run_commissions(days=2, payout=False)
        got = {c.ib.code: c.amount for c in IBCommission.objects.filter(reference__startswith="deal:701")}
        self.assertEqual(got, {self.sub.code: Decimal("5.00"), self.master.code: Decimal("3.00")})      # the sub-IB gets 5, the master keeps 8 - 5

    def test_a_sub_ib_rate_above_the_masters_is_capped_by_the_engine(self):
        from ib.services import differential_credits
        IBTypeRate.objects.create(ib=self.sub, mapping=self.m, per_lot=Decimal("20"))                    # a wrong figure must never overpay
        out = {ib.code: amount for ib, amount, _ in differential_credits([self.sub, self.master], "EURUSD", Decimal("1"), self.m.pk)}
        self.assertEqual(sum(out.values()), Decimal("8.00"))
        self.assertEqual(out[self.sub.code], Decimal("8.00"))

    def test_without_an_account_type_figure_the_rule_rates_still_apply(self):
        from ib.services import differential_credits
        self.master.plan.per_lot = Decimal("6")
        self.master.plan.save()
        out = {ib.code: amount for ib, amount, _ in differential_credits([self.sub, self.master], "EURUSD", Decimal("1"), None)}
        self.assertEqual(out, {self.master.code: Decimal("6.00")})                                       # the sub-IB's rule pays 0, so the master keeps all 6

    # ---- the IB link

    def test_the_partner_page_shows_both_links_only_to_an_ib_who_may_have_sub_ibs(self):
        self.login(self.master)
        page = self.client.get(reverse("partner_home"))
        for text in ("Link 1: for clients", "Link 2: for IBs who work under you", f"/i/{self.master.code}/", f"/r/{self.master.code}/"):
            self.assertContains(page, text)
        self.login(self.sub)
        self.assertNotContains(self.client.get(reverse("partner_home")), "Link 2")

    def test_a_person_who_signs_up_with_the_ib_link_waits_under_the_master(self):
        r = self.client.get(reverse("ib_join_link", args=[self.master.code]))
        self.assertRedirects(r, reverse("register") + f"?ibref={self.master.code}", fetch_redirect_response=False)
        page = self.client.get(reverse("register") + f"?ibref={self.master.code}")
        self.assertContains(page, "You are joining as a partner (IB) under Master")
        self.client.post(reverse("register"), signup("newib@x.io", ibref=self.master.code))
        ib = IBProfile.objects.get(client__user__email="newib@x.io")
        self.assertEqual((ib.parent_id, ib.status, ib.client.referred_by_id), (self.master.pk, "pending", None))   # waiting; not the master's client

    def test_an_ib_link_of_someone_who_may_not_invite_is_not_used(self):
        self.client.get(reverse("register") + f"?ibref={self.sub.code}")
        self.client.post(reverse("register"), signup("nope@x.io", ibref=self.sub.code))
        self.assertFalse(IBProfile.objects.filter(client__user__email="nope@x.io").exists())

    # ---- approve / reject

    def waiting(self, email="w@x.io"):
        u = get_user_model().objects.create_user(email, password=PASSWORD, email=email, first_name="Wait")
        c = Client.objects.create(user=u, country="IN")
        from ib.services import apply_under
        return apply_under(c, self.master)

    def test_the_master_approves_and_the_sub_ib_is_active_with_an_empty_rule(self):
        w = self.waiting()
        self.login(self.master)
        self.assertContains(self.client.get(reverse("partner_home")), "Requests to join under you")
        self.client.post(reverse("partner_home"), {"action": "approve_sub", "sub": w.pk})
        w.refresh_from_db()
        self.assertEqual((w.status, w.parent_id), ("active", self.master.pk))
        self.assertIsNotNone(w.plan_id)
        self.assertEqual(w.plan.per_lot, Decimal("0"))

    def test_the_master_rejects(self):
        w = self.waiting()
        self.login(self.master)
        self.client.post(reverse("partner_home"), {"action": "reject_sub", "sub": w.pk, "reason": "not now"})
        w.refresh_from_db()
        self.assertEqual(w.status, "rejected")

    def test_another_ib_cannot_decide_for_the_master(self):
        w = self.waiting()
        other = self.make_ib("other", None, can_invite=True)
        self.login(other)
        r = self.client.post(reverse("partner_home"), {"action": "approve_sub", "sub": w.pk}, follow=True)
        w.refresh_from_db()
        self.assertEqual(w.status, "pending")
        self.assertContains(r, "not one of your sub-IBs")

    # ---- give down per account type

    def test_the_account_type_table_shows_what_the_master_earns_and_keeps(self):
        self.login(self.master)
        page = self.client.get(reverse("partner_home"))
        self.assertContains(page, "what you earn and what you give down")
        self.assertContains(page, 'data-edit-type="type-%d"' % self.m.pk)
        self.client.post(reverse("partner_home"), {"action": "give_down", "mapping": self.m.pk, f"sub_{self.sub.pk}": "5"})
        row = IBTypeRate.objects.get(ib=self.sub, mapping=self.m)
        self.assertEqual(row.per_lot, Decimal("5.00"))
        self.assertEqual(list(self.sub.account_types.values_list("pk", flat=True)), [self.m.pk])        # the sub-IB's clients can open this type
        page = self.client.get(reverse("partner_home"))
        self.assertContains(page, "you keep <b>3.00</b>")

    def test_the_master_cannot_give_more_than_he_earns_and_a_blank_box_takes_it_back(self):
        self.login(self.master)
        r = self.client.post(reverse("partner_home"), {"action": "give_down", "mapping": self.m.pk, f"sub_{self.sub.pk}": "9"}, follow=True)
        self.assertFalse(IBTypeRate.objects.filter(ib=self.sub).exists())
        self.assertContains(r, "cannot get 9")
        self.client.post(reverse("partner_home"), {"action": "give_down", "mapping": self.m.pk, f"sub_{self.sub.pk}": "4"})
        self.assertTrue(IBTypeRate.objects.filter(ib=self.sub).exists())
        self.client.post(reverse("partner_home"), {"action": "give_down", "mapping": self.m.pk, f"sub_{self.sub.pk}": ""})
        self.assertFalse(IBTypeRate.objects.filter(ib=self.sub).exists())

    def test_the_master_cannot_touch_a_type_he_was_not_given_or_someone_elses_sub_ib(self):
        other = self.make_ib("other", None, can_invite=True)
        self.login(other)
        self.client.post(reverse("partner_home"), {"action": "give_down", "mapping": self.m.pk, f"sub_{self.sub.pk}": "1"})
        self.assertFalse(IBTypeRate.objects.filter(ib=self.sub).exists())               # the sub-IB is not other's

    # ---- the company sets the master's figure

    def test_staff_set_the_company_rate_per_account_type_in_the_assign_drawer(self):
        self.client.force_login(self.staff)
        other = self.make_ib("top2", None, can_invite=True)
        page = self.client.get(reverse("staff_ibs"))
        self.assertContains(page, 'name="trate_%d"' % self.m.pk)
        self.client.post(reverse("staff_ib_assign", args=[other.pk]), {"action": "save_ib", "types_form": "1", "parent": "0", "account_types": [self.m.pk], f"trate_{self.m.pk}": "7.5"})
        self.assertEqual(IBTypeRate.objects.get(ib=other, mapping=self.m).per_lot, Decimal("7.50"))
        self.client.post(reverse("staff_ib_assign", args=[other.pk]), {"action": "save_ib", "types_form": "1", "parent": "0", "account_types": [self.m.pk], f"trate_{self.m.pk}": ""})
        self.assertFalse(IBTypeRate.objects.filter(ib=other).exists())

    def test_staff_set_a_sub_ib_figure_in_the_drawer_when_the_parent_lacks_another_open_type(self):
        """Found on the live site: saving a sub-IB's types failed whenever an open type was one the parent did not have."""
        other = GroupMapping.objects.exclude(pk=self.m.pk).first()
        other.kind, other.open_for_new_accounts = "live", True
        other.save()
        self.client.force_login(self.staff)
        url = reverse("staff_ib_assign", args=[self.sub.pk])
        body = {"action": "save_ib", "types_form": "1", "parent": str(self.master.pk), "account_types": [self.m.pk]}
        r = self.client.post(url, {**body, f"trate_{self.m.pk}": "9"}, follow=True)                    # above the master's 8: refused, nothing half-saved
        self.assertContains(r, "cannot get 9")
        self.assertFalse(IBTypeRate.objects.filter(ib=self.sub).exists())
        self.assertEqual(self.sub.account_types.count(), 0)
        r = self.client.post(url, {**body, f"trate_{self.m.pk}": "5"}, follow=True)
        self.assertEqual(IBTypeRate.objects.get(ib=self.sub, mapping=self.m).per_lot, Decimal("5.00"))
        self.assertEqual(list(self.sub.account_types.values_list("pk", flat=True)), [self.m.pk])
        self.client.post(url, {**body, f"trate_{self.m.pk}": ""}, follow=True)                          # a blank box takes it back, the type stays ticked
        self.assertFalse(IBTypeRate.objects.filter(ib=self.sub).exists())
        self.assertEqual(list(self.sub.account_types.values_list("pk", flat=True)), [self.m.pk])

    def test_the_network_page_shows_the_figure_given_per_account_type(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse("staff_ib_tree"))
        self.assertContains(page, "8.00")
        self.assertContains(page, "by account type")
