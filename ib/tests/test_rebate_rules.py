"""Symbol groups, rebate rules and the account types an IB gives its clients. Test data only."""

import time
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.forms import OpenAccountForm
from clients.models import Client
from clients.services import AccountRuleError, open_account
from clients.tests import make_owner
from ib import rebate_rules as rr
from ib.models import ContractSize, IBCommission, IBPlan, IBPlanRate, IBProfile, RebateLine, SymbolGroup, SymbolGroupMember, plan_rate
from ib.services import approve_ib, apply_for_ib, attribute_referral, run_commissions
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

D = Decimal


@override_settings(CRM_MT5_FAKE="1")
class RuleBase(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        call_command("load_contract_sizes", stdout=StringIO())
        self.lev = LeverageOption.objects.create(value=100)
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True))
        self.client.force_login(self.owner)
        self.gold = SymbolGroup.objects.create(name="Gold")
        rr.add_symbols(self.gold, ["XAUUSD.c", "XAUUSD.cnt", "XAUUSD.m"])
        self.rule = IBPlan.objects.create(name="Standard", per_lot=D("4"), markup_per_lot=D("12"), auto_payout=False)

    def person(self, name, ref=None):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        if ref is not None:
            attribute_referral(c, ref.code)
        return c

    def ib(self, name, plan, parent=None):
        return IBProfile.objects.create(client=self.person(name), code=IBProfile.new_code(), status="active", plan=plan, parent=parent, can_invite=True)


class RuleTests(RuleBase):
    def test_a_group_is_made_and_filled_from_the_pages(self):
        r = self.client.post(reverse("ib_symbol_groups"), {"name": "Silver"}, follow=True)
        self.assertContains(r, "Group Silver is made")
        g = SymbolGroup.objects.get(name="Silver")
        self.client.post(reverse("ib_symbol_group", args=[g.pk]), {"action": "add_all", "q": "XAGUSD"}, follow=True)
        self.assertTrue(g.members.exists())
        self.assertTrue(all("XAGUSD" in m.symbol for m in g.members.all()))
        n = g.members.count()
        first = g.members.first().symbol
        self.client.post(reverse("ib_symbol_group", args=[g.pk]), {"action": "save_page", f"s|{first}": "1|"}, follow=True)      # tick taken off
        self.assertEqual(g.members.count(), n - 1)
        self.assertContains(self.client.post(reverse("ib_symbol_groups"), {"name": "silver"}, follow=True), "already exists")

    def test_the_group_page_lists_all_symbols_with_a_tick_and_a_rebate_box_and_saves_both(self):
        g = SymbolGroup.objects.create(name="Mine")
        page = self.client.get(reverse("ib_symbol_group", args=[g.pk]), {"q": "XAUUSD"})
        self.assertContains(page, "XAUUSD.c")
        self.assertContains(page, 'name="rate|XAUUSD.c"')
        self.assertContains(page, 'name="in|XAUUSD.c"')
        data = {"action": "save_page", "in|XAUUSD.c": "on", "s|XAUUSD.c": "0|", "rate|XAUUSD.c": "10",
                "in|XAUUSD.cnt": "on", "s|XAUUSD.cnt": "0|", "rate|XAUUSD.cnt": "",
                "s|XAUUSD.m": "0|", "rate|XAUUSD.m": "6"}                      # a rate typed on a symbol with no tick puts it in
        r = self.client.post(reverse("ib_symbol_group", args=[g.pk]), data, follow=True)
        self.assertContains(r, "3 added")
        self.assertEqual({m.symbol: m.rate for m in g.members.all()}, {"XAUUSD.c": D("10.00"), "XAUUSD.cnt": None, "XAUUSD.m": D("6.00")})
        rr.add_line(self.rule, g, mode="custom", per_lot=D("0"))
        self.assertEqual((plan_rate(self.rule, "XAUUSD.c"), plan_rate(self.rule, "XAUUSD.cnt"), plan_rate(self.rule, "XAUUSD.m")), (D("10.00"), D("4.00"), D("6.00")))
        data = {"action": "save_page", "in|XAUUSD.c": "on", "s|XAUUSD.c": "1|10.00", "rate|XAUUSD.c": "11"}       # change a rate: the rule follows
        self.client.post(reverse("ib_symbol_group", args=[g.pk]), data, follow=True)
        self.assertEqual(plan_rate(self.rule, "XAUUSD.c"), D("11.00"))
        self.assertEqual(plan_rate(self.rule, "XAUUSD.m"), D("6.00"))                                        # not on this page: untouched

    def test_a_rule_only_picks_the_group_and_the_rebates_come_from_the_group_page(self):
        r = self.client.post(reverse("ib_symbol_group", args=[self.gold.pk]), {"action": "save_page", "fill": "7", "in|XAUUSD.c": "on", "s|XAUUSD.c": "1|",
                                                                          "in|XAUUSD.cnt": "on", "s|XAUUSD.cnt": "1|", "s|XAUUSD.m": "1|", "rate|XAUUSD.m": "3"}, follow=True)
        self.assertContains(r, "Saved")
        r = self.client.post(reverse("ib_rule", args=[self.rule.pk]), {"action": "add_line", "group": self.gold.pk}, follow=True)      # no mode or amount asked
        self.assertContains(r, "is in the rule")
        self.assertEqual((plan_rate(self.rule, "XAUUSD.c"), plan_rate(self.rule, "XAUUSD.cnt")), (D("7.00"), D("7.00")))
        self.assertEqual(plan_rate(self.rule, "XAUUSD.m"), D("4.00"))                      # unticked in the page: taken out, so the rule's base rate
        self.assertNotContains(self.client.get(reverse("ib_rule", args=[self.rule.pk])), "Same rebate for all")

    def test_add_group_popup_makes_the_group_with_the_ticked_symbols_and_the_page_lists_it(self):
        r = self.client.post(reverse("ib_symbol_groups"), {"name": "Mine", "symbols": ["XAUUSD.c", "XAUUSD.cnt", "NOT.A.SYMBOL"]})
        group = SymbolGroup.objects.get(name="Mine")
        self.assertRedirects(r, reverse("ib_symbol_group", args=[group.pk]))
        self.assertEqual(sorted(group.members.values_list("symbol", flat=True)), ["XAUUSD.c", "XAUUSD.cnt"])      # a symbol the broker does not list is ignored
        page = self.client.get(reverse("ib_symbol_groups"))
        for text in ("Add Symbol Group", "Search symbols", 'name="symbols"', "XAUUSD.c", "No items selected", "2 symbols"):
            self.assertContains(page, text)
        self.assertIn("Mine", [g.name for g in self.client.get(reverse("ib_symbol_groups"), {"q": "xauusd.cnt"}).context["groups"]])
        self.assertEqual([g.name for g in self.client.get(reverse("ib_symbol_groups"), {"q": "mine"}).context["groups"]], ["Mine"])
        self.assertEqual(self.client.get(reverse("ib_symbol_groups"), {"q": "zzzz"}).context["groups"], [])

    def test_the_group_list_has_a_delete_button_that_works_only_for_a_group_no_rule_uses(self):
        free = SymbolGroup.objects.create(name="Free one")
        used = SymbolGroup.objects.create(name="Used one")
        SymbolGroupMember.objects.create(group=used, symbol="XAUUSD.c")
        rr.add_line(IBPlan.objects.create(name="Some rule", per_lot=Decimal("0")), used, mode="custom", per_lot=Decimal("0"))
        page = self.client.get(reverse("ib_symbol_groups"))
        self.assertContains(page, 'title="Delete this group"')                                   # for the free group
        self.assertContains(page, "so it cannot be deleted")                                     # for the group a rule uses
        r = self.client.post(reverse("ib_symbol_groups"), {"action": "delete", "group": used.pk}, follow=True)
        self.assertTrue(SymbolGroup.objects.filter(pk=used.pk).exists())
        self.assertContains(r, "is used by a rebate rule")
        r = self.client.post(reverse("ib_symbol_groups"), {"action": "delete", "group": free.pk}, follow=True)
        self.assertFalse(SymbolGroup.objects.filter(pk=free.pk).exists())
        self.assertContains(r, "Group Free one deleted.")
        self.assertContains(self.client.post(reverse("ib_symbol_groups"), {"action": "delete", "group": free.pk}, follow=True), "already gone")

    def test_add_rule_popup_makes_the_rule_with_the_picked_groups_and_the_list_filters(self):
        second = SymbolGroup.objects.create(name="Majors")
        rr.add_symbols(second, ["EURUSD.c"])
        empty = SymbolGroup.objects.create(name="Nothing yet")
        r = self.client.post(reverse("ib_plans"), {"name": "Premium", "groups": [self.gold.pk, second.pk, empty.pk]}, follow=True)
        self.assertContains(r, "Not added, because they have no symbols yet: Nothing yet")
        rule = IBPlan.objects.get(name="Premium")
        self.assertEqual(sorted(rule.lines.values_list("group__name", flat=True)), sorted([self.gold.name, "Majors"]))
        self.assertEqual(rule.per_lot, D("0"))
        page = self.client.get(reverse("ib_plans"))
        for text in ("Add Rule", "Add from symbol group", "Premium", "Rule Name"):
            self.assertContains(page, text)
        self.assertEqual([x.name for x in self.client.get(reverse("ib_plans"), {"q": "premium"}).context["rules"]], ["Premium"])
        self.assertEqual([x.name for x in self.client.get(reverse("ib_plans"), {"q": "majors"}).context["rules"]], ["Premium"])        # also finds a rule by its group
        IBPlan.objects.filter(pk=rule.pk).update(active=False)
        self.assertEqual([x.name for x in self.client.get(reverse("ib_plans"), {"status": "off"}).context["rules"]], ["Premium"])
        self.assertNotIn("Premium", [x.name for x in self.client.get(reverse("ib_plans"), {"status": "on"}).context["rules"]])
        self.assertEqual(self.client.post(reverse("ib_plans"), {"name": "Premium"}, follow=True).status_code, 200)            # a used name is refused, nothing doubled
        self.assertEqual(IBPlan.objects.filter(name__iexact="Premium").count(), 1)

    def test_pages_have_a_clean_title(self):
        for name, args in (("ib_plans", []), ("ib_symbol_groups", []), ("ib_rule", [self.rule.pk])):
            html = self.client.get(reverse(name, args=args)).content.decode()
            title = html.split("<title>")[1].split("</title>")[0]
            self.assertNotIn("<", title)

    def test_the_rules_list_shows_which_ibs_are_on_each_rule_and_which_are_on_a_custom_copy(self):
        one = self.ib("one", self.rule)
        lone = self.ib("lone", self.rule)
        copy = IBPlan.objects.create(name="Custom " + lone.code, per_lot=D("5"), owner_ib=lone, auto_payout=False)
        lone.plan = copy
        lone.save()
        page = self.client.get(reverse("ib_plans"))
        row = page.content.decode().split(">Standard</a>")[1].split("</tr>")[0]
        self.assertIn(one.code, row)
        self.assertNotIn(lone.code, row)
        self.assertContains(page, "IBs on a custom copy")
        self.assertContains(page, lone.code)

    def test_the_rule_page_gives_the_rule_to_the_ticked_ibs(self):
        other = IBPlan.objects.create(name="Other", per_lot=D("1"), auto_payout=False)
        one, two = self.ib("one", other), self.ib("two", other)
        sub = self.ib("sub", IBPlan.objects.create(name="Sub", per_lot=D("0.5"), auto_payout=False), one)
        page = self.client.get(reverse("ib_rule", args=[self.rule.pk]))
        self.assertContains(page, "Give this rule to IBs")
        self.assertNotContains(page, f'value="{sub.pk}"')                                     # sub-IBs keep what their parent gave
        r = self.client.post(reverse("ib_rule", args=[self.rule.pk]), {"action": "give", "ib": [one.pk, sub.pk]}, follow=True)
        self.assertContains(r, f"given to {one.code}")
        one.refresh_from_db(), two.refresh_from_db(), sub.refresh_from_db()
        self.assertEqual((one.plan_id, two.plan_id), (self.rule.pk, other.pk))
        self.assertEqual(sub.plan.name, "Sub")

    def test_every_symbol_is_on_one_page_and_the_whole_list_can_be_ticked_and_saved_at_once(self):
        g = SymbolGroup.objects.create(name="Everything")
        page = self.client.get(reverse("ib_symbol_group", args=[g.pk]))
        total = ContractSize.objects.count()
        self.assertEqual(page.content.decode().count('name="rate|'), total)
        data = {"action": "save_page"}
        for symbol in ContractSize.objects.values_list("symbol", flat=True):
            data[f"s|{symbol}"] = "0|"
            data[f"in|{symbol}"] = "on"
            data[f"rate|{symbol}"] = ""
        r = self.client.post(reverse("ib_symbol_group", args=[g.pk]), data, follow=True)
        self.assertContains(r, f"{total} added")
        self.assertEqual(g.members.count(), total)

    def test_same_rebate_for_all_pays_every_symbol_of_the_group_and_others_the_base_rate(self):
        rr.add_line(self.rule, self.gold, mode="same", per_lot=D("9"))
        for s in ("XAUUSD.c", "XAUUSD.cnt", "XAUUSD.m"):
            self.assertEqual(plan_rate(self.rule, s), D("9.00"), s)
        self.assertEqual(plan_rate(self.rule, "EURUSD.c"), D("4.00"))
        self.assertEqual(plan_rate(self.rule, "XAUUSD.b"), D("4.00"))             # a similar name that is not in the group: the exact symbol decides

    def test_changing_the_group_updates_every_rule_that_uses_it(self):
        rr.add_line(self.rule, self.gold, mode="same", per_lot=D("9"))
        rr.add_symbols(self.gold, ["XAUUSD.b"])
        self.assertEqual(plan_rate(self.rule, "XAUUSD.b"), D("9.00"))
        rr.remove_symbols(self.gold, ["XAUUSD.m"])
        self.assertEqual(plan_rate(self.rule, "XAUUSD.m"), D("4.00"))

    def group_rates(self, group, **rates):
        """Type the rebates on a group page (the symbols are ticked)."""
        data = {"action": "save_page"}
        for symbol, value in rates.items():
            symbol = symbol.replace("_", ".")
            data.update({f"in|{symbol}": "on", f"s|{symbol}": "0|", f"rate|{symbol}": str(value)})
        return self.client.post(reverse("ib_symbol_group", args=[group.pk]), data, follow=True)

    def test_each_symbol_gets_the_rebate_typed_in_its_group_and_a_symbol_without_one_gets_nothing(self):
        rule = IBPlan.objects.create(name="Clean", per_lot=D("0"), auto_payout=False)           # a new rule has no fallback
        g = SymbolGroup.objects.create(name="Mine")
        self.group_rates(g, XAUUSD_c="10", XAUUSD_cnt="7")
        self.client.post(reverse("ib_rule", args=[rule.pk]), {"action": "add_line", "group": g.pk}, follow=True)
        self.assertEqual((plan_rate(rule, "XAUUSD.c"), plan_rate(rule, "XAUUSD.cnt")), (D("10.00"), D("7.00")))
        self.assertEqual((plan_rate(rule, "XAUUSD.m"), plan_rate(rule, "EURUSD.c")), (D("0"), D("0")))
        self.group_rates(g, XAUUSD_c="11")                                                        # change it in the group: the rule follows
        self.assertEqual(plan_rate(rule, "XAUUSD.c"), D("11.00"))
        self.client.post(reverse("ib_rule", args=[rule.pk]), {"action": "delete_line", "line": rule.lines.get().pk}, follow=True)
        self.assertEqual(plan_rate(rule, "XAUUSD.c"), D("0"))

    def test_a_rule_with_two_groups_pays_each_symbol_from_its_own_group(self):
        rule = IBPlan.objects.create(name="Two", per_lot=D("0"), auto_payout=False)
        gold, majors = SymbolGroup.objects.create(name="G"), SymbolGroup.objects.create(name="M")
        self.group_rates(gold, XAUUSD_c="10")
        self.group_rates(majors, EURUSD_c="3", GBPUSD_c="4")
        for g in (gold, majors):
            self.client.post(reverse("ib_rule", args=[rule.pk]), {"action": "add_line", "group": g.pk}, follow=True)
        self.assertEqual([plan_rate(rule, s) for s in ("XAUUSD.c", "EURUSD.c", "GBPUSD.c", "USDJPY.c")], [D("10.00"), D("3.00"), D("4.00"), D("0")])
        self.assertFalse(self.client.get(reverse("ib_rule", args=[rule.pk])).context["overlaps"])
        self.group_rates(majors, XAUUSD_c="2")                                                    # the same symbol now in two groups: the page warns
        page = self.client.get(reverse("ib_rule", args=[rule.pk]))
        self.assertEqual(list(page.context["overlaps"]), ["XAUUSD.c"])
        self.assertContains(page, "sit in two groups")

    def test_the_company_markup_is_set_and_checked_for_each_group(self):
        rule = IBPlan.objects.create(name="Marked", per_lot=D("0"), auto_payout=False)
        gold, majors = SymbolGroup.objects.create(name="G"), SymbolGroup.objects.create(name="M")
        self.group_rates(gold, XAUUSD_c="8")
        self.group_rates(majors, EURUSD_c="2")
        lines = {g: rr.add_line(rule, g, mode="custom", per_lot=D("0")) for g in (gold, majors)}
        r = self.client.post(reverse("ib_rule", args=[rule.pk]), {"action": "set_markup", "line": lines[gold].pk, "markup_per_lot": "10"}, follow=True)
        self.assertContains(r, "Markup of G saved")
        self.ib("holder", rule)                                                                   # an IB on the rule, so the checks look at it
        self.assertContains(self.group_rates(gold, XAUUSD_c="11"), "Not saved")                   # 11 is above gold's markup of 10
        self.assertEqual(plan_rate(rule, "XAUUSD.c"), D("8.00"))
        self.assertNotContains(self.group_rates(majors, EURUSD_c="50"), "Not saved")              # the other group has no markup: not checked
        self.assertEqual(plan_rate(rule, "EURUSD.c"), D("50.00"))
        self.client.post(reverse("ib_rule", args=[rule.pk]), {"action": "set_markup", "line": lines[gold].pk, "markup_per_lot": ""}, follow=True)   # cleared
        self.assertContains(self.group_rates(gold, XAUUSD_c="11"), "Saved")

    def test_a_rule_with_ibs_on_it_cannot_be_deleted_and_a_free_one_can(self):
        rule = IBPlan.objects.create(name="Busy", per_lot=D("0"), auto_payout=False)
        holder = self.ib("holder", rule)
        r = self.client.post(reverse("ib_rule", args=[rule.pk]), {"action": "delete_rule"}, follow=True)
        self.assertContains(r, "IBs are still on this rule")
        self.assertTrue(IBPlan.objects.filter(pk=rule.pk).exists())
        holder.plan = self.rule
        holder.save()
        r = self.client.post(reverse("ib_rule", args=[rule.pk]), {"action": "delete_rule"}, follow=True)
        self.assertContains(r, "Rule deleted")
        self.assertFalse(IBPlan.objects.filter(pk=rule.pk).exists())
        from django.db.models import ProtectedError
        with self.assertRaises(ProtectedError):                                                  # the model itself refuses too: no silent loss of an IB's rule
            self.rule.delete() if not IBProfile.objects.filter(plan=self.rule).exists() else IBPlan.objects.get(pk=holder.plan_id).delete()

    def test_a_sub_ib_keeps_the_rate_its_parent_gave_when_the_rule_is_changed_on_the_parent(self):
        rr.add_line(self.rule, self.gold, mode="same", per_lot=D("8"))
        top = self.ib("top", self.rule)
        sub_rule = IBPlan.objects.create(name="Sub", per_lot=D("3"), auto_payout=False, owner_ib=top)
        sub = self.ib("sub", sub_rule, top)
        approve_ib(sub, plan=self.rule, payout_account=None, actor=self.owner)                    # approving a sub-IB never swaps its plan
        sub.refresh_from_db()
        self.assertEqual(sub.plan_id, sub_rule.pk)
        self.client.post(reverse("ib_rule", args=[self.rule.pk]), {"action": "give", "ib": [top.pk, sub.pk]}, follow=True)
        sub.refresh_from_db()
        self.assertEqual(sub.plan_id, sub_rule.pk)

    def test_the_report_lists_custom_copies_fallbacks_and_second_sources_and_changes_nothing(self):
        top = self.ib("top", self.rule)
        custom = IBPlan.objects.create(name="Custom " + top.code, per_lot=D("5"), owner_ib=top, auto_payout=False)
        top.plan = custom
        top.save()
        rr.add_line(self.rule, self.gold, mode="same", per_lot=D("9"))
        IBPlanRate.objects.create(plan=self.rule, symbol_mask="XAU*", per_lot=D("2"))
        before = (IBPlan.objects.count(), IBPlanRate.objects.count(), IBProfile.objects.filter(plan=custom).count())
        out = StringIO()
        call_command("ib_rebate_report", stdout=out)
        text = out.getvalue()
        self.assertIn(top.code, text)
        self.assertIn("Custom " + top.code, text)
        self.assertIn("fallback 4.00", text)
        self.assertIn("older row(s) also match", text)
        self.assertIn("nothing was changed", text)
        self.assertEqual(before, (IBPlan.objects.count(), IBPlanRate.objects.count(), IBProfile.objects.filter(plan=custom).count()))

    def test_a_sub_ib_rule_cannot_pay_more_than_the_rule_of_the_ib_above(self):
        rr.add_line(self.rule, self.gold, mode="same", per_lot=D("8"))
        top = self.ib("top", self.rule)
        sub_rule = IBPlan.objects.create(name="Sub", per_lot=D("3"), auto_payout=False)
        self.ib("sub", sub_rule, top)
        rr.add_line(sub_rule, self.gold, mode="same", per_lot=D("8"))                    # equal: allowed
        with self.assertRaises(AccountRuleError):
            rr.change_line(sub_rule.lines.get(), mode="same", per_lot=D("9"))              # above the 8 the top IB gets on gold
        self.assertEqual(plan_rate(sub_rule, "XAUUSD.c"), D("8.00"))
        with self.assertRaises(AccountRuleError):
            rr.add_symbols(SymbolGroup.objects.create(name="Other"), ["XAUUSD.b"])           # unused group: fine, no rule to break
            line = rr.add_line(sub_rule, SymbolGroup.objects.get(name="Other"), mode="same", per_lot=D("9"))

    def test_rates_from_the_older_system_keep_working_and_a_line_wins_for_the_same_symbol(self):
        IBPlanRate.objects.create(plan=self.rule, symbol_mask="@gold", per_lot=D("6"))
        IBPlanRate.objects.create(plan=self.rule, symbol_mask="XAUUSD.c", per_lot=D("5"))     # hand-made exact row
        self.assertEqual(plan_rate(self.rule, "XAUUSD.c"), D("5.00"))
        rr.add_line(self.rule, self.gold, mode="same", per_lot=D("9"))
        self.assertEqual(plan_rate(self.rule, "XAUUSD.c"), D("9.00"))
        self.assertEqual(plan_rate(self.rule, "XAUUSD.b"), D("6.00"))                         # the family row is untouched
        r = self.client.get(reverse("ib_rule", args=[self.rule.pk]))
        self.assertContains(r, "Rates from the older system")
        old = IBPlanRate.objects.get(plan=self.rule, symbol_mask="@gold")
        self.client.post(reverse("ib_rule", args=[self.rule.pk]), {"action": "drop_old", "old": [old.pk]}, follow=True)
        self.assertEqual(plan_rate(self.rule, "XAUUSD.b"), D("4.00"))

    def test_a_group_used_by_a_rule_cannot_be_deleted(self):
        rr.add_line(self.rule, self.gold, mode="same", per_lot=D("9"))
        r = self.client.post(reverse("ib_symbol_group", args=[self.gold.pk]), {"action": "delete"}, follow=True)
        self.assertContains(r, "still uses this group")
        self.assertTrue(SymbolGroup.objects.filter(pk=self.gold.pk).exists())

    def test_the_symbol_list_can_be_loaded_with_one_press(self):
        ContractSize.objects.all().delete()
        self.assertContains(self.client.get(reverse("ib_symbol_group", args=[self.gold.pk])), "Load the symbol list")
        r = self.client.post(reverse("ib_symbol_group", args=[self.gold.pk]), {"action": "load_symbols"}, follow=True)
        self.assertContains(r, "symbol list is loaded")
        self.assertEqual(ContractSize.objects.count(), 2392)

    def test_partners_and_clients_cannot_open_these_pages(self):
        ib = self.ib("someone", self.rule)
        self.client.force_login(ib.client.user)
        for name, args in (("ib_symbol_groups", []), ("ib_plans", []), ("ib_rule", [self.rule.pk]), ("ib_symbol_group", [self.gold.pk])):
            self.assertNotEqual(self.client.get(reverse(name, args=args)).status_code, 200, name)


class IBPageTests(RuleBase):
    def setUp(self):
        super().setUp()
        self.m1 = GroupMapping.objects.filter(kind="live").first() or GroupMapping.objects.all()[0]
        self.mappings = list(GroupMapping.objects.all()[:2])
        for m in self.mappings:
            m.kind, m.open_for_new_accounts = "live", True
            m.save()
        self.top = self.ib("top", None)

    def test_the_rule_and_the_account_types_are_given_on_the_ib_page_and_saved(self):
        rr.add_line(self.rule, self.gold, mode="same", per_lot=D("9"))
        url = reverse("staff_ib_detail", args=[self.top.pk])
        page = self.client.get(url)
        self.assertContains(page, "Rebate rule")
        self.assertContains(page, "Account types this IB's clients can open")
        r = self.client.post(url, {"action": "approve", "plan": self.rule.pk, "types_form": "1", "account_types": [self.mappings[0].pk]}, follow=True)
        self.assertContains(r, "IB activated")
        self.top.refresh_from_db()
        self.assertEqual(self.top.plan_id, self.rule.pk)
        self.assertEqual(list(self.top.account_types.values_list("pk", flat=True)), [self.mappings[0].pk])
        self.assertContains(r, "XAUUSD".replace("XAUUSD", "Gold"))                        # the page lists the rule's groups
        self.client.post(url, {"action": "approve", "plan": self.rule.pk, "types_form": "1"}, follow=True)      # none ticked: all allowed again
        self.assertFalse(self.top.account_types.exists())

    def test_a_client_who_joined_through_an_ib_sees_only_that_ibs_account_types(self):
        self.top.account_types.set([self.mappings[0]])
        joined = self.person("joined", ref=self.top)
        form = OpenAccountForm(kind="live", client=joined)
        self.assertEqual(list(form.fields["mapping"].queryset.values_list("pk", flat=True)), [self.mappings[0].pk])
        self.assertFalse(OpenAccountForm({"mapping": self.mappings[1].pk, "leverage": self.lev.pk}, kind="live", client=joined).is_valid())
        self.assertTrue(OpenAccountForm({"mapping": self.mappings[0].pk, "leverage": self.lev.pk}, kind="live", client=joined).is_valid())
        walk_in = self.person("walkin")
        self.assertEqual(OpenAccountForm(kind="live", client=walk_in).fields["mapping"].queryset.count(), 2)

    def test_a_sub_ib_with_no_list_uses_the_list_of_the_ib_above_and_an_ib_with_no_list_shows_all(self):
        sub = self.ib("sub", IBPlan.objects.create(name="Sub", per_lot=D("1"), auto_payout=False), self.top)
        joined = self.person("joined", ref=sub)
        self.assertEqual(OpenAccountForm(kind="live", client=joined).fields["mapping"].queryset.count(), 2)
        self.top.account_types.set([self.mappings[1]])
        self.assertEqual(list(OpenAccountForm(kind="live", client=joined).fields["mapping"].queryset.values_list("pk", flat=True)), [self.mappings[1].pk])


class TradeRebateTests(RuleBase):
    def test_a_client_who_trades_a_symbol_of_the_group_gives_the_ib_the_rate_of_the_rule(self):
        m = GroupMapping.objects.all()[0]
        m.kind, m.open_for_new_accounts = "live", True
        m.save()
        rr.save_group_page(self.gold, ticked={"XAUUSD.c", "XAUUSD.cnt"}, was={"XAUUSD.c", "XAUUSD.cnt"}, rates={"XAUUSD.c": D("10")}, shown={"XAUUSD.c", "XAUUSD.cnt"})
        rr.add_line(self.rule, self.gold, mode="custom", per_lot=D("0"))                    # the rule only picks the group
        c = self.person("ibperson")
        acc, _ = open_account(c, m, self.lev, "live", actor=self.owner)
        ib = apply_for_ib(c)
        approve_ib(ib, plan=self.rule, payout_account=acc, actor=self.owner)
        trader = self.person("trader", ref=ib)                                              # signs up through the IB's link
        t_acc, _ = open_account(trader, m, self.lev, "live", actor=self.owner)
        now = int(time.time())
        deals = _FAKE_ACCOUNTS[t_acc.login]["deals"]
        deals.append(DealInfo(ticket=1, time=now, action=0, entry=1, symbol="XAUUSD.c", volume_lots=2.0, price=1, profit=0, swap=0, commission=0, comment=""))
        deals.append(DealInfo(ticket=2, time=now, action=1, entry=1, symbol="EURUSD.c", volume_lots=1.0, price=1, profit=0, swap=0, commission=0, comment=""))
        run_commissions(days=2, payout=False, actor=self.owner)
        got = {c.symbol: c.amount for c in IBCommission.objects.filter(kind="lot", ib=ib)}
        self.assertEqual(got, {"XAUUSD.c": D("20.00"), "EURUSD.c": D("4.00")})
