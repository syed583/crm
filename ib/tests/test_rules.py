"""The two money rules: a sub-IB never above its parent, and the rebates never above the company's markup per lot. Test data only.

The contract-size tests load the broker's real symbol list (ib/data/contract_sizes.csv) into the test database only.
"""

from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import AccountRuleError
from clients.tests import make_owner
from ib.models import ContractSize, IBPlan, IBPlanRate, IBProfile, IBSpreadOption, plan_rate
from ib.rules import ContractSizeError, guarded, markup_usd_per_lot, per_lot_split, violations
from ib.services import set_parent, set_spread
from mt5.importer import import_groups
from mt5.models import MT5Group
from mt5.tests.test_importer import SAMPLE

D = Decimal


@override_settings(CRM_MT5_FAKE="1")
class RuleTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        if not ContractSize.objects.exists():
            call_command("load_contract_sizes", stdout=StringIO())
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True))
        self.client.force_login(self.owner)
        # a chain: master 8 USD per lot, sub-IB 5, sub-sub-IB 3; the company's markup is 10 per lot
        self.master = self.ib("master", 8, None, markup=10)
        self.sub = self.ib("sub", 5, self.master)
        self.subsub = self.ib("subsub", 3, self.sub)

    def person(self, name):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        return Client.objects.create(user=u, country="AE", kyc_status="approved")

    def ib(self, name, rate, parent, markup=0):
        plan = IBPlan.objects.create(name=f"plan {name}", per_lot=D(rate), markup_per_lot=D(markup), auto_payout=False)
        return IBProfile.objects.create(client=self.person(name), code=IBProfile.new_code(), status="active", plan=plan, parent=parent, can_invite=True)

    def option(self, usd, points=10):
        group = MT5Group.objects.exclude(ib_spread__isnull=False).first()
        return IBSpreadOption.objects.create(name=f"spread {usd}", markup_points=points, usd_per_lot=D(usd), group=group)

    # ---- the markup rule
    def test_a_rebate_equal_to_the_markup_is_allowed(self):
        with guarded():
            self.master.plan.per_lot = D("10")                    # 10 = the markup: allowed
            self.master.plan.save()
        self.master.plan.refresh_from_db()
        self.assertEqual(self.master.plan.per_lot, D("10.00"))

    def test_a_rebate_above_the_markup_is_blocked_and_nothing_is_saved(self):
        with self.assertRaises(AccountRuleError) as e:
            with guarded():
                self.master.plan.per_lot = D("10.01")
                self.master.plan.save()
        self.assertIn("markup", str(e.exception))
        self.master.plan.refresh_from_db()
        self.assertEqual(self.master.plan.per_lot, D("8.00"))

    def test_the_spread_earning_counts_toward_the_total(self):
        self.master.spread_option = self.option("2")              # 8 + 2 = 10: equal, allowed
        self.master.save()
        self.assertEqual(violations(), {})
        with self.assertRaises(AccountRuleError):                 # 8 + 3 = 11 > 10
            with guarded():
                o = self.master.spread_option
                o.usd_per_lot = D("3")
                o.save()
        self.master.spread_option.refresh_from_db()
        self.assertEqual(self.master.spread_option.usd_per_lot, D("2.00"))

    def group_page(self, group, rate):
        return self.client.post(reverse("ib_symbol_group", args=[group.pk]),
                                {"action": "save_page", "in|XAUUSD.c": "on", "s|XAUUSD.c": "0|", "rate|XAUUSD.c": str(rate)}, follow=True)

    def test_the_group_page_blocks_a_rate_above_the_markup_of_that_group(self):
        from ib import rebate_rules as rr
        from ib.models import SymbolGroup
        g = SymbolGroup.objects.create(name="Gold")
        self.group_page(g, "9")
        rr.add_line(self.master.plan, g, mode="custom", per_lot=D("0"), markup=D("10"))
        self.assertContains(self.group_page(g, "11"), "Not saved")                 # above the group's markup of 10
        self.assertContains(self.group_page(g, "10"), "Saved")                     # equal: allowed

    def test_a_markup_of_zero_means_not_set_and_checks_nothing(self):
        self.master.plan.markup_per_lot = D("0")
        self.master.plan.per_lot = D("500")
        self.master.plan.save()
        self.assertFalse([k for k in violations() if k.startswith(("plan:", "chain:"))])

    # ---- company keeps, three levels
    def test_three_level_chain_shares_and_company_keeps(self):
        s = per_lot_split(self.subsub, "EURUSD")
        self.assertEqual(s["top"], self.master)
        self.assertEqual(s["top_rebate"], D("8.00"))
        self.assertEqual([(o.code, a, lvl) for o, a, lvl in s["shares"]],
                         [(self.subsub.code, D("3.00"), 1), (self.sub.code, D("2.00"), 2), (self.master.code, D("3.00"), 3)])
        self.assertEqual(sum(a for _, a, _ in s["shares"]), s["top_rebate"])        # the shares add up to the top IB's rebate
        self.assertEqual(s["keeps"], D("2.00"))                                      # 10 - 8

    def test_company_keeps_less_the_spread_earning(self):
        self.subsub.spread_option = self.option("1.5")
        self.subsub.save()
        self.assertEqual(per_lot_split(self.subsub, "EURUSD")["keeps"], D("0.50"))   # 10 - 8 - 1.5

    def test_a_family_markup_overrides_the_plans(self):
        IBPlanRate.objects.create(plan=self.master.plan, symbol_mask="@gold", per_lot=D("12"), markup_per_lot=D("20"))
        self.assertEqual(per_lot_split(self.sub, "XAUUSD")["keeps"], D("8.00"))      # 20 - 12
        self.assertEqual(per_lot_split(self.sub, "EURUSD")["keeps"], D("2.00"))

    def test_company_keeps_is_not_set_when_there_is_no_markup(self):
        self.master.plan.markup_per_lot = D("0")
        self.master.plan.save()
        self.assertIsNone(per_lot_split(self.sub, "EURUSD")["keeps"])

    # ---- the re-parent rule
    def test_moving_an_ib_under_a_parent_with_a_lower_rate_is_blocked(self):
        other = self.ib("other", 4, None)                          # 4 USD, the moved sub-IB pays 5
        with self.assertRaises(AccountRuleError) as e:
            set_parent(self.sub, other, actor=self.owner)
        self.assertIn("cannot be above", str(e.exception))
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.parent_id, self.master.pk)

    def test_moving_an_ib_under_a_parent_with_an_equal_or_higher_rate_is_allowed(self):
        equal, higher = self.ib("equal", 5, None), self.ib("higher", 9, None)
        set_parent(self.sub, equal, actor=self.owner)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.parent_id, equal.pk)
        set_parent(self.sub, higher, actor=self.owner)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.parent_id, higher.pk)

    def test_the_move_screen_shows_the_reason(self):
        other = self.ib("other2", 4, None)
        r = self.client.post(reverse("staff_ib_detail", args=[self.sub.pk]), {"action": "set_parent", "parent": other.pk}, follow=True)
        self.assertContains(r, "cannot be above")

    # ---- the plan-change rule
    def test_a_plan_change_that_puts_a_sub_ib_above_its_parent_is_blocked(self):
        with self.assertRaises(AccountRuleError):
            with guarded():
                self.master.plan.per_lot = D("4")                   # the sub-IB pays 5: now above its parent
                self.master.plan.save()
        self.master.plan.refresh_from_db()
        self.assertEqual(self.master.plan.per_lot, D("8.00"))

    def test_a_group_rate_change_through_the_screen_that_puts_a_sub_ib_above_its_parent_is_blocked(self):
        from ib import rebate_rules as rr
        from ib.models import IBPlanRate, SymbolGroup
        g = SymbolGroup.objects.create(name="Gold")
        self.group_page(g, "8")
        rr.add_line(self.master.plan, g, mode="custom", per_lot=D("0"))
        IBPlanRate.objects.create(plan=self.sub.plan, symbol_mask="XAUUSD.c", per_lot=D("5"))      # the sub-IB gets 5 on this symbol
        self.assertContains(self.group_page(g, "4"), "Not saved")                                 # the parent would get 4: below its sub-IB
        self.assertEqual(plan_rate(self.master.plan, "XAUUSD.c"), D("8.00"))
        self.assertContains(self.group_page(g, "6"), "Saved")
        self.assertEqual(plan_rate(self.master.plan, "XAUUSD.c"), D("6.00"))

    # ---- old data is left alone
    def test_a_problem_that_was_already_there_does_not_block_an_unrelated_change(self):
        self.master.plan.per_lot = D("4")                          # already wrong (sub-IB 5 > 4), written the old way, not through the guard
        self.master.plan.save()
        self.assertTrue(violations())
        with guarded():
            self.master.plan.name = "renamed"                      # unrelated change: allowed
            self.master.plan.save()
        with self.assertRaises(AccountRuleError):                  # making it worse is not
            with guarded():
                self.master.plan.per_lot = D("3")
                self.master.plan.save()

    def test_the_report_lists_old_problems_and_changes_nothing(self):
        self.master.plan.per_lot = D("4")
        self.master.plan.save()
        out = StringIO()
        call_command("ib_rules_report", stdout=out)
        self.assertIn(self.sub.code, out.getvalue())
        self.assertIn("Nothing was changed", out.getvalue())
        self.master.plan.refresh_from_db()
        self.assertEqual(self.master.plan.per_lot, D("4.00"))

    # ---- partners never see the company's figures
    def test_a_partner_choosing_a_spread_is_refused_without_figures(self):
        self.master.spread_option = None
        o = self.option("5")                                       # 8 + 5 = 13 > 10
        with self.assertRaises(AccountRuleError) as e:
            set_spread(self.master, o, actor=self.owner)
        self.assertNotIn("10", str(e.exception))
        self.assertNotIn("markup", str(e.exception).lower())

    def test_the_partner_page_does_not_show_the_markup_or_what_the_company_keeps(self):
        self.client.force_login(self.master.client.user)
        r = self.client.get(reverse("partner_home"))
        self.assertNotContains(r, "Company keeps")
        self.assertNotContains(r, "Company markup")

    # ---- contract sizes: exact symbol names from the broker's list
    def load_sizes(self):
        call_command("load_contract_sizes", stdout=StringIO())

    def test_the_loader_reads_all_symbols_and_names_the_eight_without_a_contract_size(self):
        out = StringIO()
        call_command("load_contract_sizes", stdout=out)
        self.assertEqual(ContractSize.objects.count(), 2392)
        no_size = sorted(ContractSize.objects.filter(contract_size__isnull=True).values_list("symbol", flat=True))
        self.assertEqual(no_size, ["GC27G.sa", "GC27G.sn", "GNIFTY26Z.sn", "GNIFTY26Z.sn1", "GNIFTYZ.test", "INRUSD26Z.sn", "SI27H.sa", "SI27H.sn"])
        self.assertIn("8 without a contract size", out.getvalue())
        call_command("load_contract_sizes", stdout=StringIO())                       # a second run changes nothing and adds nothing
        self.assertEqual(ContractSize.objects.count(), 2392)

    def test_the_exact_symbol_decides_the_contract_size(self):
        self.load_sizes()
        self.assertEqual(ContractSize.objects.get(symbol="XAUUSD.c").contract_size, D("100"))
        self.assertEqual(ContractSize.objects.get(symbol="XAUUSD.cnt").contract_size, D("1"))
        # 30 points on gold, 2 digits: one point = 0.01
        self.assertEqual(markup_usd_per_lot("XAUUSD.c", 30), D("30.00"))              # 30 x 0.01 x 100
        self.assertEqual(markup_usd_per_lot("XAUUSD.cnt", 30), D("0.30"))             # 30 x 0.01 x 1, per MT5 lot of the mini contract
        # per standard lot (what rebates are counted in) the two agree: the mini contract is a hundredth of a standard lot
        self.assertEqual(markup_usd_per_lot("XAUUSD.cnt", 30, standard=True), D("30.00"))
        self.assertEqual(markup_usd_per_lot("XAUUSD.c", 30, standard=True), D("30.00"))

    def test_the_base_name_is_never_used(self):
        self.load_sizes()
        self.assertFalse(ContractSize.objects.filter(symbol="XAUUSD").exists())
        with self.assertRaises(ContractSizeError):
            markup_usd_per_lot("XAUUSD", 30)

    def test_a_symbol_without_a_contract_size_is_blocked_not_guessed(self):
        self.load_sizes()
        for name in ("GC27G.sa", "SI27H.sn", "INRUSD26Z.sn"):
            with self.assertRaises(ContractSizeError) as e:
                markup_usd_per_lot(name, 10)
            self.assertIn("no contract size", str(e.exception))

    def test_a_profit_currency_other_than_usd_is_blocked_until_a_rate_is_held(self):
        self.load_sizes()
        self.assertEqual(markup_usd_per_lot("EURUSD.c", 10), D("10.00"))              # 10 x 0.00001 x 100000, profit in USD
        with self.assertRaises(ContractSizeError) as e:
            markup_usd_per_lot("USDJPY.c", 10)                                        # profit in JPY
        self.assertIn("JPY", str(e.exception))
