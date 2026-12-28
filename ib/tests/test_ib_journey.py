"""The whole IB journey as the people use it, through the pages (not the services): one super IB, sub-IBs under it, the links they copy, and the clients who sign up with them.

Super IB applies -> staff activates -> staff allows invitations -> super IB invites a sub-IB and copies the invitation link -> the sub-IB signs up with it ->
staff activates the sub-IB -> a client opens the sub-IB's short link /r/CODE/ and registers -> the client is under the sub-IB, the sub-IB under the super IB.
"""

import re
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client as WebClient, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from clients.tests import make_owner
from ib.models import IBAssignment, IBInvitation, IBPlan, IBProfile
from ib.tests.test_referral_link import PASSWORD, signup

User = get_user_model()


@override_settings(CRM_MT5_FAKE="1", PUBLIC_URL="")
class IBJourneyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = make_owner(User.objects.create_user("owner", password="o" * 12, is_staff=True))
        self.plan = IBPlan.objects.create(name="Top plan", per_lot=Decimal("10.00"), auto_payout=False)
        self.web = WebClient()                                   # a visitor with no login, like someone who clicked a link in a message

    # ------------------------------------------------------------------ helpers: what a person does on the pages

    def register(self, email, ref=None, web=None, **extra):
        """A new person signs up. ref: the address they open first (their partner's link), then the sign-up form."""
        web = web or WebClient()
        if ref:
            first = web.get(ref, follow=True)
            self.assertEqual(first.status_code, 200)
        r = web.post(reverse("register"), signup(email, **extra), follow=True)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return web, Client.objects.get(user__email=email)

    def apply_as_partner(self, client, **extra):
        web = WebClient()
        web.force_login(client.user)
        data = {"previous_broker": "Old Broker", "trading_years": "4", "ib_since": "2023-01", "monthly_lots": "50", "website": "", "notes": "", **extra}
        r = web.post(reverse("partner_home"), data, follow=True)
        self.assertEqual(r.status_code, 200)
        return web, IBProfile.objects.get(client=client)

    def staff_web(self):
        web = WebClient()
        web.force_login(self.staff)
        return web

    def activate(self, ib, *, plan=None, invite=False):
        """Staff open the IB's page and press Activate (the old, long way)."""
        web = self.staff_web()
        data = {"action": "approve"}
        if plan:
            data["plan"] = plan.pk
        web.post(reverse("staff_ib_detail", args=[ib.pk]), data)
        if invite:
            web.post(reverse("staff_ib_detail", args=[ib.pk]), {"action": "toggle_invite"})
        ib.refresh_from_db()
        return ib

    def super_ib(self, email="super@x.io"):
        _, client = self.register(email)
        web, ib = self.apply_as_partner(client)
        self.assertEqual(ib.status, "pending")
        self.activate(ib, plan=self.plan, invite=True)
        self.assertEqual((ib.status, ib.can_invite, ib.parent_id), ("active", True, None))
        return web, ib

    def invite_sub(self, web, name="Sub One", email="sub1@x.io", rate="6"):
        web.post(reverse("partner_home"), {"action": "invite", "name": name, "email": email, "country": "India", "rate_base": rate})
        link = web.session.get("new_invite") or web.get(reverse("partner_home")).context.get("new_invite")
        return link["link"] if link else None

    # ------------------------------------------------------------------ 1. the super IB

    def test_a_client_applies_waits_for_staff_and_gets_a_link_only_after_activation(self):
        _, client = self.register("boss@x.io")
        web, ib = self.apply_as_partner(client)
        self.assertEqual(ib.status, "pending")
        self.assertRegex(ib.code, r"^[A-Z0-9]{8}$")
        page = web.get(reverse("partner_home"))
        self.assertContains(page, "Your link activates once we approve the application.")
        self.assertNotContains(page, f"/r/{ib.code}/")
        self.activate(ib, plan=self.plan)
        page = web.get(reverse("partner_home"))
        self.assertEqual(page.context["link"], f"http://testserver/r/{ib.code}/")
        self.assertContains(page, "Copy link")

    def test_a_second_application_does_not_make_a_second_partner(self):
        _, client = self.register("twice@x.io")
        web, ib = self.apply_as_partner(client)
        web.post(reverse("partner_home"), {"previous_broker": "Other", "trading_years": "1", "ib_since": "2024-01", "monthly_lots": "1"}, follow=True)
        self.assertEqual(IBProfile.objects.filter(client=client).count(), 1)
        self.assertEqual(IBProfile.objects.get(client=client).code, ib.code)

    def test_an_application_with_missing_answers_is_refused_with_a_reason(self):
        _, client = self.register("incomplete@x.io")
        web = WebClient()
        web.force_login(client.user)
        r = web.post(reverse("partner_home"), {"previous_broker": "", "trading_years": "3", "ib_since": "2023-01", "monthly_lots": "5"}, follow=True)
        self.assertContains(r, "Tell us which broker you worked with as an IB.")
        self.assertFalse(IBProfile.objects.filter(client=client).exists())

    # ------------------------------------------------------------------ 2. the super IB's own link

    def test_a_client_who_opens_the_super_ibs_link_and_signs_up_is_under_the_super_ib(self):
        _, boss = self.super_ib()
        link = f"/r/{boss.code}/"
        page = self.web.get(link, follow=True)
        self.assertContains(page, "You are joining through your partner")
        _, new = self.register("c1@x.io", ref=link)
        new.refresh_from_db()
        self.assertEqual(new.referred_by_id, boss.pk)
        self.assertTrue(IBAssignment.objects.filter(client=new, ib=boss, effective_to__isnull=True, source="referral").exists())
        self.assertIn(new, list(boss.referred_clients))

    def test_the_link_works_in_lower_case_and_with_the_old_ref_address(self):
        _, boss = self.super_ib()
        _, a = self.register("c2@x.io", ref=f"/r/{boss.code.lower()}/")
        _, b = self.register("c3@x.io", ref=f"/partner/join/?ref={boss.code.lower()}")
        _, c = self.register("c4@x.io", ref=f"/register/?ref={boss.code}")
        for client in (a, b, c):
            client.refresh_from_db()
            self.assertEqual(client.referred_by_id, boss.pk, client.user.email)

    def test_the_partner_is_remembered_when_the_visitor_browses_away_before_signing_up(self):
        _, boss = self.super_ib()
        web = WebClient()
        web.get(f"/r/{boss.code}/", follow=True)
        web.get("/login/")
        web.get("/register/")                                          # back to the sign-up page without the code in the address
        _, new = self.register("c5@x.io", web=web)
        new.refresh_from_db()
        self.assertEqual(new.referred_by_id, boss.pk)

    def test_a_client_without_any_link_has_no_partner(self):
        _, new = self.register("plain@x.io")
        self.assertIsNone(new.referred_by_id)
        self.assertFalse(IBAssignment.objects.filter(client=new).exists())

    def test_a_wrong_code_still_lets_the_person_register_without_a_partner(self):
        page = self.web.get("/r/NOSUCH99/", follow=True)
        self.assertContains(page, "not active")
        _, new = self.register("wrong@x.io", ref="/r/NOSUCH99/")
        self.assertIsNone(new.referred_by_id)

    def test_the_link_of_a_partner_who_is_not_active_does_not_link_anyone(self):
        _, client = self.register("late@x.io")
        _, ib = self.apply_as_partner(client)                           # still waiting for staff
        _, new = self.register("early@x.io", ref=f"/r/{ib.code}/")
        self.assertIsNone(new.referred_by_id)

    def test_a_suspended_partners_link_stops_linking_new_clients(self):
        _, boss = self.super_ib()
        self.staff_web().post(reverse("staff_ib_detail", args=[boss.pk]), {"action": "suspend"})
        _, new = self.register("susp@x.io", ref=f"/r/{boss.code}/")
        self.assertIsNone(new.referred_by_id)

    def test_the_last_link_a_visitor_opens_is_the_one_that_counts(self):
        _, one = self.super_ib("s1@x.io")
        _, c2 = self.register("s2@x.io")
        web2, two = self.apply_as_partner(c2)
        self.activate(two, plan=self.plan)
        web = WebClient()
        web.get(f"/r/{one.code}/", follow=True)
        _, new = self.register("pick@x.io", ref=f"/r/{two.code}/", web=web)
        new.refresh_from_db()
        self.assertEqual(new.referred_by_id, two.pk)

    def test_a_partner_cannot_make_themselves_their_own_client(self):
        _, boss = self.super_ib()
        from ib.services import attribute_referral
        self.assertIsNone(attribute_referral(boss.client, boss.code))
        boss.client.refresh_from_db()
        self.assertIsNone(boss.client.referred_by_id)

    def test_a_signed_up_client_is_not_moved_by_a_later_link(self):
        _, one = self.super_ib("m1@x.io")
        _, new = self.register("stay@x.io", ref=f"/r/{one.code}/")
        _, c2 = self.register("m2@x.io")
        _, two = self.apply_as_partner(c2)
        self.activate(two, plan=self.plan)
        from ib.services import attribute_referral
        self.assertIsNone(attribute_referral(new, two.code))
        new.refresh_from_db()
        self.assertEqual(new.referred_by_id, one.pk)

    # ------------------------------------------------------------------ 3. invite a sub-IB and copy the link

    def test_a_super_ib_who_may_not_invite_gets_a_clear_refusal(self):
        _, client = self.register("noinvite@x.io")
        web, ib = self.apply_as_partner(client)
        self.activate(ib, plan=self.plan, invite=False)
        r = web.post(reverse("partner_home"), {"action": "invite", "name": "Nobody", "rate_base": "1"}, follow=True)
        self.assertContains(r, "not allowed to invite")
        self.assertFalse(IBInvitation.objects.exists())

    def test_the_invitation_link_is_shown_once_and_a_sub_ib_who_uses_it_waits_under_the_super_ib(self):
        web, boss = self.super_ib()
        link = self.invite_sub(web)
        self.assertIsNotNone(link, "the partner page must hand over the invitation link")
        self.assertRegex(link, r"/partner/invite/[A-Za-z0-9_-]+/$")
        sub_web, sub_client = self.register_from_invite(link, "sub1@x.io")
        sub = IBProfile.objects.get(client=sub_client)
        self.assertEqual((sub.parent_id, sub.status), (boss.pk, "pending"))
        self.assertEqual(sub.depth, 2)
        self.assertEqual(sub.plan.per_lot, Decimal("6.00"))              # the rate the super IB offered, not the top plan's
        self.assertEqual(sub.plan.owner_ib_id, sub.pk)
        inv = IBInvitation.objects.get()
        self.assertEqual((inv.status, inv.accepted_by_id), ("accepted", sub.pk))

    def register_from_invite(self, link, email):
        web = WebClient()
        path = link.replace("http://testserver", "")
        self.assertEqual(web.get(path).status_code, 200)
        r = web.post(path, signup(email), follow=True)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return web, Client.objects.get(user__email=email)

    def test_the_invitation_link_cannot_be_used_twice_or_after_it_is_cancelled(self):
        web, boss = self.super_ib()
        link = self.invite_sub(web)
        self.register_from_invite(link, "once@x.io")
        again = WebClient().get(link.replace("http://testserver", ""))
        self.assertContains(again, "no longer valid")
        link2 = self.invite_sub(web, name="Second", email="two@x.io")
        inv = IBInvitation.objects.get(status="open")
        web.post(reverse("partner_home"), {"action": "cancel_invite", "invite": inv.pk})
        self.assertContains(WebClient().get(link2.replace("http://testserver", "")), "no longer valid")

    def test_the_invitation_link_stops_working_after_two_weeks(self):
        web, boss = self.super_ib()
        link = self.invite_sub(web)
        IBInvitation.objects.update(expires_at=timezone.now() - timezone.timedelta(minutes=1))
        self.assertContains(WebClient().get(link.replace("http://testserver", "")), "no longer valid")

    def test_a_sub_ib_cannot_be_offered_more_than_the_super_ib_earns(self):
        web, boss = self.super_ib()
        web.post(reverse("partner_home"), {"action": "invite", "name": "Greedy", "email": "g@x.io", "country": "India", "rate_base": "11"}, follow=True)
        self.assertFalse(IBInvitation.objects.exists())
        r = web.post(reverse("partner_home"), {"action": "invite", "name": "Greedy", "email": "g@x.io", "country": "India", "rate_base": "11"}, follow=True)
        self.assertContains(r, "cannot be above")

    def test_an_existing_client_can_accept_an_invitation_while_logged_in(self):
        web, boss = self.super_ib()
        link = self.invite_sub(web, email="old@x.io")
        _, old = self.register("old@x.io")
        w = WebClient()
        w.force_login(old.user)
        path = link.replace("http://testserver", "")
        self.assertEqual(w.get(path).status_code, 200)
        w.post(path, {}, follow=True)
        sub = IBProfile.objects.get(client=old)
        self.assertEqual((sub.parent_id, sub.status), (boss.pk, "pending"))

    def test_a_sub_ib_cannot_be_activated_before_the_super_ib_is(self):
        _, client = self.register("topwait@x.io")
        _, top = self.apply_as_partner(client)                           # not active
        _, sc = self.register("subx@x.io")
        sub = IBProfile.objects.create(client=sc, code=IBProfile.new_code(), parent=top, status="pending")
        self.staff_web().post(reverse("staff_ib_detail", args=[sub.pk]), {"action": "approve"})
        sub.refresh_from_db()
        self.assertEqual(sub.status, "pending")

    # ------------------------------------------------------------------ 4. a client under a sub-IB

    def build_tree(self):
        web, boss = self.super_ib()
        link = self.invite_sub(web)
        sub_web, sub_client = self.register_from_invite(link, "sub1@x.io")
        sub = IBProfile.objects.get(client=sub_client)
        self.activate(sub)
        # the sub-IB invites a sub-sub-IB: the super IB lets them
        self.staff_web().post(reverse("staff_ib_detail", args=[sub.pk]), {"action": "toggle_invite"})
        return web, boss, sub_web, sub

    def test_a_client_who_opens_the_sub_ibs_link_is_under_the_sub_ib_and_the_super_ib_sees_the_branch(self):
        web, boss, sub_web, sub = self.build_tree()
        self.assertEqual((sub.status, sub.parent_id), ("active", boss.pk))
        sub_link = sub_web.get(reverse("partner_home")).context["link"]
        self.assertEqual(sub_link, f"http://testserver/r/{sub.code}/")
        page = self.web.get(sub_link.replace("http://testserver", ""), follow=True)
        self.assertContains(page, "You are joining through your partner")
        _, new = self.register("under-sub@x.io", ref=sub_link.replace("http://testserver", ""))
        new.refresh_from_db()
        self.assertEqual(new.referred_by_id, sub.pk)
        self.assertEqual([x.pk for x in sub.referred_clients], [new.pk])
        self.assertEqual(boss.referred_clients.count(), 0)                     # not the super IB's own client, but inside its branch
        from ib.services import ib_for_client_at, chain_at
        self.assertEqual(ib_for_client_at(new, timezone.now()).pk, sub.pk)
        self.assertEqual([x.pk for x in chain_at(sub, timezone.now())], [sub.pk, boss.pk])

    def test_the_partner_pages_show_the_client_and_the_branch_to_the_right_partners(self):
        web, boss, sub_web, sub = self.build_tree()
        _, new = self.register("seen@x.io", ref=f"/r/{sub.code}/")
        sub_page = sub_web.get(reverse("partner_home"))
        self.assertIn(new.pk, [c.pk for c in sub_page.context["referrals"]])
        boss_page = web.get(reverse("partner_home"))
        self.assertEqual([c["ib"].pk for c in boss_page.context["children"]], [sub.pk])
        self.assertNotIn(new.pk, [c.pk for c in boss_page.context["referrals"]])        # the super IB's own list holds only their own clients
        stranger = WebClient()
        _, other = self.register("other@x.io")
        stranger.force_login(other.user)
        self.assertEqual(stranger.get(reverse("partner_home")).context["ib"], None)         # a plain client sees the apply form, nobody's numbers

    def test_staff_see_the_tree_with_the_super_ib_and_the_sub_ib_and_the_depth(self):
        web, boss, sub_web, sub = self.build_tree()
        page = self.staff_web().get(reverse("staff_ib_tree"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, boss.code)
        self.assertContains(page, sub.code)
        lst = self.staff_web().get(reverse("staff_ibs"))
        rows = {r["ib"].code: r for r in lst.context["rows"]}
        self.assertEqual((rows[boss.code]["depth"], rows[sub.code]["depth"]), (1, 2))

    def test_a_sub_ib_can_invite_a_sub_sub_ib_with_lower_rates_only(self):
        web, boss, sub_web, sub = self.build_tree()
        link = self.invite_sub(sub_web, name="Deep", email="deep@x.io", rate="4")
        self.assertIsNotNone(link)
        _, dc = self.register_from_invite(link, "deep@x.io")
        deep = IBProfile.objects.get(client=dc)
        self.assertEqual((deep.parent_id, deep.depth), (sub.pk, 3))
        sub_web.post(reverse("partner_home"), {"action": "invite", "name": "Over", "email": "o@x.io", "country": "India", "rate_base": "7"}, follow=True)
        self.assertEqual(IBInvitation.objects.filter(parent=sub).count(), 1)        # 7 is above the sub-IB's own 6: refused

    def test_the_tree_cannot_be_deeper_than_the_limit(self):
        from core.models import Setting
        Setting.objects.update_or_create(key="ib_max_depth", defaults={"value": "2"})
        web, boss, sub_web, sub = self.build_tree()
        sub_web.post(reverse("partner_home"), {"action": "invite", "name": "TooDeep", "email": "td@x.io", "country": "India", "rate_base": "3"}, follow=True)
        self.assertFalse(IBInvitation.objects.filter(parent=sub).exists())

    def test_staff_can_put_a_client_under_a_partner_and_move_a_partner_under_another(self):
        web, boss, sub_web, sub = self.build_tree()
        _, plain = self.register("moved@x.io")
        staff = self.staff_web()
        staff.post(reverse("staff_ib_detail", args=[sub.pk]), {"action": "add_client", "find_by": "email", "value": "moved@x.io"})
        plain.refresh_from_db()
        self.assertEqual(plain.referred_by_id, sub.pk)
        _, c2 = self.register("other-top@x.io")
        _, top2 = self.apply_as_partner(c2)
        self.activate(top2, plan=self.plan)
        staff.post(reverse("staff_ib_detail", args=[sub.pk]), {"action": "set_parent", "parent": top2.pk})
        sub.refresh_from_db()
        self.assertEqual(sub.parent_id, top2.pk)

    # ------------------------------------------------------------------ 5. the invitation link itself (what a person copies)

    @override_settings(PUBLIC_URL="https://stox50.ai/")
    def test_the_invitation_link_uses_the_public_address_like_the_partners_own_link(self):
        web, boss = self.super_ib()
        link = self.invite_sub(web)
        self.assertTrue(link.startswith("https://stox50.ai/partner/invite/"), link)
        self.assertEqual(web.get(reverse("partner_home")).context["link"], f"https://stox50.ai/r/{boss.code}/")

    def test_the_invitation_link_has_a_copy_button_and_a_lost_link_can_be_replaced(self):
        web, boss = self.super_ib()
        first = self.invite_sub(web)
        page = web.get(reverse("partner_home"), follow=True)
        self.assertContains(page, 'id="invite-copy"')
        self.assertNotContains(web.get(reverse("partner_home")), first)             # shown once: gone after the page is opened again
        inv = IBInvitation.objects.get()
        web.post(reverse("partner_home"), {"action": "new_invite_link", "invite": inv.pk})
        second = web.get(reverse("partner_home")).context["new_invite"]["link"]
        self.assertNotEqual(first, second)
        self.assertContains(WebClient().get(first.replace("http://testserver", "")), "no longer valid")      # the old link is dead
        _, sub_client = self.register_from_invite(second, "sub1@x.io")                                         # the new one works
        self.assertEqual(IBProfile.objects.get(client=sub_client).parent_id, boss.pk)
        r = web.post(reverse("partner_home"), {"action": "new_invite_link", "invite": inv.pk}, follow=True)      # accepted now: no new link for it
        self.assertContains(r, "not waiting any more")

    def test_a_partner_who_tests_their_own_link_while_logged_in_is_told_why_nothing_happens(self):
        web, boss = self.super_ib()
        r = web.get(f"/r/{boss.code}/", follow=True)
        self.assertContains(r, "private window")
        link = self.invite_sub(web)
        r = web.get(link.replace("http://testserver", ""))
        self.assertContains(r, "logged in as a partner already")

    # ------------------------------------------------------------------ 6. staff: one-click activation on the list

    def pending_top(self, email="p1@x.io"):
        _, client = self.register(email)
        _, ib = self.apply_as_partner(client)
        return ib

    def quick(self, action, ib, **more):
        return self.staff_web().post(reverse("staff_ibs"), {"action": action, "ib": ib.pk, **more}, follow=True)

    def test_the_list_shows_a_waiting_box_with_an_activate_button_for_each_new_partner(self):
        ib = self.pending_top()
        page = self.staff_web().get(reverse("staff_ibs"))
        self.assertContains(page, 'id="waiting-ibs"')
        self.assertContains(page, "1 partner waiting for approval")
        self.assertContains(page, 'value="quick_activate"')
        self.assertContains(page, f'data-ib="{ib.code}"')
        self.assertEqual([r["ib"].pk for r in page.context["waiting"]], [ib.pk])
        self.assertEqual(page.context["only_plan"], self.plan)                          # one plan only: it is preselected
        self.activate(ib, plan=self.plan)
        self.assertNotContains(self.staff_web().get(reverse("staff_ibs")), 'id="waiting-ibs"')

    def test_one_click_activates_a_top_partner_with_a_plan_and_gives_the_link(self):
        ib = self.pending_top()
        r = self.quick("quick_activate", ib, plan=self.plan.pk, can_invite="on")
        ib.refresh_from_db()
        self.assertEqual((ib.status, ib.plan_id, ib.can_invite, ib.approved_by_id), ("active", self.plan.pk, True, self.staff.pk))
        self.assertContains(r, f"{ib.code} is active and may invite sub-IBs")
        self.assertContains(r, f"/r/{ib.code}/")
        ib2 = self.pending_top("p2@x.io")
        self.quick("quick_activate", ib2, plan=self.plan.pk)                           # the box not ticked: no invitation right
        ib2.refresh_from_db()
        self.assertEqual((ib2.status, ib2.can_invite), ("active", False))

    def test_one_click_without_a_plan_is_refused_for_a_top_partner(self):
        ib = self.pending_top()
        r = self.quick("quick_activate", ib)
        self.assertContains(r, "Choose a plan")
        ib.refresh_from_db()
        self.assertEqual(ib.status, "pending")

    def test_a_sub_ib_is_activated_with_one_click_only_when_its_parent_is_active(self):
        _, client = self.register("par@x.io")
        _, top = self.apply_as_partner(client)                                         # waiting
        _, sc = self.register("kid@x.io")
        kid = IBProfile.objects.create(client=sc, code=IBProfile.new_code(), parent=top, status="pending")
        page = self.staff_web().get(reverse("staff_ibs"))
        self.assertContains(page, f"Activate {top.code} first")
        r = self.quick("quick_activate", kid)
        self.assertContains(r, "not active yet")
        self.quick("quick_activate", top, plan=self.plan.pk, can_invite="on")
        self.quick("quick_activate", kid)
        kid.refresh_from_db()
        self.assertEqual(kid.status, "active")

    def test_the_invite_switch_suspend_and_turn_down_work_from_the_list(self):
        web, boss = self.super_ib()
        self.quick("quick_toggle_invite", boss)
        boss.refresh_from_db()
        self.assertFalse(boss.can_invite)
        self.quick("quick_toggle_invite", boss)
        boss.refresh_from_db()
        self.assertTrue(boss.can_invite)
        self.quick("quick_suspend", boss)
        boss.refresh_from_db()
        self.assertEqual(boss.status, "suspended")
        r = self.quick("quick_suspend", boss)
        self.assertContains(r, "is not active")
        self.quick("quick_activate", boss, plan=self.plan.pk, can_invite="on")        # activate again
        boss.refresh_from_db()
        self.assertEqual(boss.status, "active")
        ib = self.pending_top("rej@x.io")
        self.quick("quick_reject", ib, reason="Please send proof of your past clients")
        ib.refresh_from_db()
        self.assertEqual((ib.status, ib.reject_reason), ("rejected", "Please send proof of your past clients"))
        self.assertEqual(web.get(reverse("partner_home")).status_code, 200)         # the partner page still opens for the active partner

    def test_only_staff_who_handle_money_can_use_the_quick_buttons(self):
        from django.contrib.auth.models import Group
        from core.models import ensure_roles
        ib = self.pending_top()
        ensure_roles()
        sales = User.objects.create_user("seller", password="s" * 12, is_staff=True)
        sales.groups.add(Group.objects.get(name="Sales"))
        web = WebClient()
        web.force_login(sales)
        self.assertNotEqual(web.post(reverse("staff_ibs"), {"action": "quick_activate", "ib": ib.pk, "plan": self.plan.pk}).status_code, 200)   # no access: refused or sent away
        self.assertEqual(WebClient().post(reverse("staff_ibs"), {"action": "quick_activate", "ib": ib.pk, "plan": self.plan.pk}).status_code, 302)   # not logged in: sent to log in
        ib.refresh_from_db()
        self.assertEqual(ib.status, "pending")

    # ------------------------------------------------------------------ 7. money: a client of the sub-IB pays the sub-IB and the super IB the difference

    def test_a_client_who_signed_up_under_a_sub_ib_pays_the_sub_ib_and_the_super_ib_the_difference(self):
        import time
        from clients.services import open_account
        from ib.models import IBCommission
        from ib.services import run_commissions
        from mt5.importer import import_groups
        from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
        from mt5.models import GroupMapping, LeverageOption
        from mt5.tests.test_importer import SAMPLE
        import_groups(SAMPLE, "json")
        lev = LeverageOption.objects.create(value=100)
        mapping = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        mapping.kind, mapping.open_for_new_accounts = "live", True
        mapping.save()
        web, boss, sub_web, sub = self.build_tree()                                  # super IB 10 USD per lot, sub-IB 6
        _, trader = self.register("trader@x.io", ref=f"/r/{sub.code}/")
        Client.objects.filter(pk=trader.pk).update(kyc_status="approved")
        trader.refresh_from_db()
        acc, _ = open_account(trader, mapping, lev, "live", actor=self.staff)
        # the deal happens just after the client joined: a whole second later, because the join time has fractions of a second
        # (a faster password hasher made this test fail by chance when both fell in the same second)
        _FAKE_ACCOUNTS[acc.login]["deals"].append(DealInfo(ticket=9001, time=int(time.time()) + 2, action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=1,
                                                          profit=0, swap=0, commission=0, comment=""))
        run_commissions(days=2, payout=False)
        earned = {c.ib.code: c.amount for c in IBCommission.objects.filter(reference__startswith="deal:9001")}
        self.assertEqual(earned, {sub.code: Decimal("6.00"), boss.code: Decimal("4.00")})
