"""Reports split into pages, honest client-account figures, the team report without imported clients, and the staff search box."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction
from clients.services import attach_existing_login, open_account, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import DealInfo, UserInfo, _FAKE_ACCOUNTS
from mt5.models import GroupMapping, LeverageOption, MT5Group
from mt5.tests.test_importer import SAMPLE
from portal import team_report
from sales.models import Lead, Stage

U = get_user_model()


@override_settings(CRM_MT5_FAKE="1")
class PagesTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(U.objects.create_user("staff", password="s" * 12, is_staff=True))
        self.saved = dict(_FAKE_ACCOUNTS)
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(self.saved)))

    def person(self, name, **extra):
        user = U.objects.create_user(name, password="p" * 12, first_name=name.title(), last_name="Test", email=f"{name}@x.io")
        return Client.objects.create(user=user, country="AE", kyc_status="approved", **extra)

    # ---- the client accounts page
    def test_floating_pl_is_worked_out_from_the_last_sync_so_equity_adds_up(self):
        c = self.person("amy")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        TradingAccount.objects.filter(pk=acc.pk).update(last_balance=1000.0, last_credit=100.0, last_equity=1250.0, last_synced_at=timezone.now())
        staff_post_transaction(acc, "deposit", Decimal("900"), method="bank", reference="", note="", actor=self.staff)
        TradingAccount.objects.filter(pk=acc.pk).update(last_balance=1000.0, last_credit=100.0, last_equity=1250.0)
        self.client.force_login(self.staff)
        page = self.client.get(reverse("client_accounts"))
        t = page.context["totals"]
        self.assertEqual((t["balance"], t["credit"], t["equity"], t["floating"]), (1000.0, 100.0, 1250.0, 150.0))
        self.assertEqual(round(t["balance"] + t["credit"] + t["floating"], 2), t["equity"])          # the numbers agree with each other
        self.assertContains(page, "from last sync")
        self.assertEqual(page.context["rows"][0]["client_result"], round(1250 - 100 - 900, 2))

    def test_an_account_without_deposit_history_shows_no_result_until_it_is_read_from_mt5(self):
        c = self.person("bob")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        TradingAccount.objects.filter(pk=acc.pk).update(last_balance=500.0, last_credit=0.0, last_equity=500.0)
        _FAKE_ACCOUNTS[acc.login].update(balance=500.0, credit=0.0, deals=[
            DealInfo(ticket=1, time=int(timezone.now().timestamp()) - 86400, action=2, entry=0, symbol="", volume_lots=0, price=0, profit=800.0, swap=0, commission=0, comment=""),
            DealInfo(ticket=2, time=int(timezone.now().timestamp()) - 3600, action=2, entry=0, symbol="", volume_lots=0, price=0, profit=-300.0, swap=0, commission=0, comment="")])
        self.client.force_login(self.staff)
        page = self.client.get(reverse("client_accounts"))
        self.assertContains(page, "history not loaded")
        self.assertIsNone(page.context["rows"][0].get("client_result"))
        self.assertEqual((page.context["history_known"], page.context["history_unknown"]), (0, 1))
        live = self.client.get(reverse("client_accounts"), {"live": "1"})
        row = live.context["rows"][0]
        self.assertEqual((row["deposits"], row["withdrawals"], row["net_deposits"], row["history"], row["client_result"]), (800.0, 300.0, 500.0, "MT5", 0.0))

    # ---- the report pages
    def test_the_reports_are_separate_pages_with_tabs_and_sources_show_how_many_became_clients(self):
        stage = Stage.objects.first() or Stage.objects.create(name="New", sort_order=1)
        won = self.person("cara")
        Lead.objects.create(first_name="A", source="web form", stage=stage, client=won)
        Lead.objects.create(first_name="B", source="web form", stage=stage)
        Lead.objects.create(first_name="C", source="referral", stage=stage)
        self.client.force_login(self.staff)
        for name in ("reports", "reports_sales", "reports_money", "client_accounts"):
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Sales: leads &amp; agents")                           # the tab bar is on every page
            self.assertContains(r, "Client accounts &amp; P/L")
        sales = self.client.get(reverse("reports_sales"))
        by = {r["name"]: r for r in sales.context["sources"]}
        self.assertEqual((by["Web form".lower()]["n"], by["web form"]["won"], by["web form"]["rate"], by["referral"]["won"]), (2, 1, 50, 0))
        self.assertContains(sales, "Became clients")
        self.assertNotContains(self.client.get(reverse("reports")), "Leads by source")      # the overview no longer holds every table

    def test_money_pages_ignore_moves_between_a_clients_own_accounts(self):
        c = self.person("dan")
        a, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        staff_post_transaction(a, "deposit", Decimal("300"), method="bank", reference="", note="", actor=self.staff)
        staff_post_transaction(a, "deposit", Decimal("77"), method="internal", reference="move", note="", actor=self.staff)
        self.client.force_login(self.staff)
        k = self.client.get(reverse("reports")).context["kpis"]
        self.assertEqual((k["deposits"], k["deposit_count"], k["funded"]), (Decimal("300.00"), 1, 1))
        money = list(self.client.get(reverse("reports_money")).context["money"])
        self.assertEqual([(r["type"], r["amount"]) for r in money], [("deposit", Decimal("300.00"))])

    def test_money_tab_filters_by_today_and_by_dates(self):
        from datetime import timedelta
        c = self.person("kim")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        old = staff_post_transaction(acc, "deposit", Decimal("40"), method="bank", reference="", note="", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal("300"), method="bank", reference="", note="", actor=self.staff)
        ten_days_ago = timezone.now() - timedelta(days=10)
        Transaction.objects.filter(pk=old.pk).update(reviewed_at=ten_days_ago, requested_at=ten_days_ago)
        self.client.force_login(self.staff)
        get = lambda **q: self.client.get(reverse("reports_money"), q)                                   # noqa: E731
        amount = lambda r: [(x["type"], x["amount"]) for x in r.context["money"]]                         # noqa: E731
        today = get(today=1)
        self.assertEqual((amount(today), today.context["period_label"]), ([("deposit", Decimal("300.00"))], "Today"))
        self.assertContains(today, 'name="gfrom"')
        day = ten_days_ago.astimezone(timezone.get_current_timezone()).date().isoformat()
        one_day = get(gfrom=day, gto=day)
        self.assertEqual(amount(one_day), [("deposit", Decimal("40.00"))])
        self.assertEqual(one_day.context["period_label"], f"{day} to {day}")
        self.assertEqual(amount(get(gfrom=day)), [("deposit", Decimal("340.00"))])                        # from that day until now
        self.assertEqual(amount(get(days=30)), [("deposit", Decimal("340.00"))])
        self.assertEqual(amount(get(days=7)), [("deposit", Decimal("300.00"))])
        self.assertEqual(self.client.get(reverse("money_csv"), {"today": 1}).content.decode().count("\n"), 2)   # the header and today's one deposit

    def test_daily_net_deposit_tab_shows_deposits_less_withdrawals_per_day(self):
        from datetime import timedelta
        c = self.person("lee")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        old = staff_post_transaction(acc, "deposit", Decimal("500"), method="bank", reference="", note="", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal("300"), method="bank", reference="", note="", actor=self.staff)
        staff_post_transaction(acc, "withdrawal", Decimal("120"), method="bank", reference="", note="", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal("77"), method="internal", reference="move", note="", actor=self.staff)      # a move: not counted
        before = timezone.now() - timedelta(days=3)
        Transaction.objects.filter(pk=old.pk).update(reviewed_at=before)
        self.client.force_login(self.staff)
        page = self.client.get(reverse("reports_daily"))
        table = page.context["table"]
        self.assertEqual([(r["deposit"], r["withdrawal"], r["net"]) for r in table], [(Decimal("300.00"), Decimal("120.00"), Decimal("180.00")), (Decimal("500.00"), Decimal(0), Decimal("500.00"))])
        self.assertEqual((page.context["totals"]["net"], page.context["totals"]["deposits"], page.context["totals"]["withdrawals"]), (Decimal("680.00"), 2, 1))
        self.assertContains(page, "Daily net deposit")
        self.assertEqual(len(self.client.get(reverse("reports_daily"), {"today": 1}).context["table"]), 1)
        self.assertContains(self.client.get(reverse("reports_money")), "Daily net deposit")                                        # the tab is in the report tabs

    # ---- the team report
    def test_clients_and_accounts_brought_in_from_mt5_are_not_new_registrations_or_new_accounts(self):
        real = self.person("eve")
        open_account(real, self.m, self.lev, "live", actor=self.staff)
        imported = self.person("ivo", imported_from_mt5=True)
        g = MT5Group.objects.get(pk=self.m.group_id)
        attach_existing_login(imported, UserInfo(login=777001, name="Ivo", email="ivo@x.io", group=g.name, leverage=100, country="", phone="", comment="", rights=0,
                                                 registration=0, last_access=0, balance=10.0, equity=10.0, credit=0.0), actor=self.staff, backend="fake")
        self.assertTrue(TradingAccount.objects.get(login=777001).attached_existing)
        today = __import__("django.utils.timezone", fromlist=["localdate"]).localdate()      # the CRM's day (UTC), not the PC's
        r = team_report.build(today, today, with_volume=False)
        self.assertEqual((r["registrations"], r["new_accounts"], r["imported"]), (1, 1, 1))
        lines = dict(team_report.lines(r))
        self.assertEqual(lines["New registrations"], "1")
        self.assertEqual(lines["New live accounts"], "1")
        self.assertEqual(lines["Brought in from MT5 (not counted above)"], "1")

    # ---- the search box
    def test_staff_search_finds_clients_logins_and_leads_and_an_exact_login_opens_the_account(self):
        c = self.person("frank")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        Lead.objects.create(first_name="Frankie", email="frankie@lead.io", stage=Stage.objects.first() or Stage.objects.create(name="New", sort_order=1))
        self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_search"), {"q": "fran"})
        self.assertContains(r, "Frank Test")
        self.assertContains(r, "Frankie")
        self.assertRedirects(self.client.get(reverse("staff_search"), {"q": str(acc.login)}), reverse("staff_account_detail", args=[acc.pk]), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("staff_search"), {"q": "zzzz"}), "Nothing found")
        self.assertContains(self.client.get(reverse("dashboard")), 'name="q"')              # the box is in the menu on every staff page
        self.client.force_login(c.user)
        self.assertNotEqual(self.client.get(reverse("staff_search"), {"q": "fran"}).status_code, 200)


@override_settings(CRM_MT5_FAKE="1")
class SymbolsByGroupTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.addCleanup(cache.clear)
        import_groups(SAMPLE, "json")
        names = [g["name"] for g in SAMPLE["groups"]]
        self.good = GroupMapping.objects.get(group__name=names[0])
        self.good.kind = "live"
        self.good.save()
        self.odd = MT5Group.objects.create(name="real" + chr(92) + "mystery", present_in_last_import=True)
        self.staff = make_owner(U.objects.create_user("owner", password="s" * 12, is_staff=True))
        self.saved = dict(_FAKE_ACCOUNTS)
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(self.saved)))
        _FAKE_ACCOUNTS.clear()
        for login, group in ((810001, names[0]), (810002, names[0]), (810003, self.odd.name)):
            _FAKE_ACCOUNTS[login] = {"name": f"Acc {login}", "email": "", "group": group, "leverage": 100, "balance": 10.0, "credit": 0.0, "deals": []}
        self.client.force_login(self.staff)

    def test_the_account_number_opens_its_group_and_a_wrong_number_says_so(self):
        r = self.client.get(reverse("symbol_groups"), {"find": "810001"})
        self.assertRedirects(r, f"{reverse('symbol_groups')}?group={self.good.group_id}&login=810001", fetch_redirect_response=False)
        page = self.client.get(r["Location"])
        self.assertContains(page, "Account 810001")
        self.assertContains(page, "trades in this group")
        self.assertContains(self.client.get(reverse("symbol_groups"), {"find": "999999"}), "MT5 has no account number 999999")
        # a group the CRM does not know yet
        _FAKE_ACCOUNTS[810009] = {"name": "X", "email": "", "group": "real" + chr(92) + "new", "leverage": 100, "balance": 1.0, "credit": 0.0, "deals": []}
        self.assertContains(self.client.get(reverse("symbol_groups"), {"find": "810009"}), "does not know yet")

    def test_the_table_counts_accounts_on_the_server_and_can_be_filtered(self):
        page = self.client.get(reverse("symbol_groups"))
        by = {r["g"].name: r for r in page.context["table"]}
        self.assertEqual((by[self.good.group.name]["on_server"], by[self.odd.name]["on_server"]), (2, 1))
        self.assertEqual(page.context["table"][0]["g"].name, self.good.group.name)            # the busiest group first
        only_odd = self.client.get(reverse("symbol_groups"), {"kind": "unassigned", "used": "1"}).context["table"]
        self.assertEqual([r["g"].name for r in only_odd], [self.odd.name])
        by_name = self.client.get(reverse("symbol_groups"), {"find": "myst"}).context["table"]
        self.assertEqual([r["g"].name for r in by_name], [self.odd.name])

    def test_the_mapping_check_names_what_is_wrong_and_goes_quiet_when_it_is_fixed(self):
        page = self.client.get(reverse("symbol_groups"))
        self.assertContains(page, "Mapping check: 1 thing to fix")
        self.assertContains(page, "1 accounts sit in 1 group(s) that are not set up")
        self.assertContains(page, "mystery")
        GroupMapping.objects.update_or_create(group=self.odd, defaults={"kind": "live"})
        from django.core.cache import cache
        cache.clear()
        self.assertContains(self.client.get(reverse("symbol_groups")), "everything checked is set up correctly")


@override_settings(CRM_MT5_FAKE="1")
class LivePnlMappingTests(SymbolsByGroupTests):
    def test_live_pnl_says_how_many_accounts_sit_in_groups_that_are_not_set_up(self):
        d = self.client.get(reverse("live_pnl_json"), {"scope": "everyone"}).json()
        self.assertEqual((d["unmapped"], d["unmapped_groups"]), (1, 1))
        self.assertContains(self.client.get(reverse("live_pnl")), "unmapped_note")

    def test_the_partner_plans_page_is_written_in_plain_words(self):
        r = self.client.get(reverse("ib_plans"))
        for text in ("Partner plans", "How a partner earns", "When clients trade", "for every 1 lot traded", "Share of deposits", "Reward for a new funded client", "Payout", "Advanced: a special rate"):
            self.assertContains(r, text)
        self.assertNotContains(r, "run_ib_commissions")
        self.assertNotContains(r, "CPA")
        from decimal import Decimal
        from ib.models import IBPlan
        IBPlan.objects.create(name="Gold", per_lot=Decimal("8"))
        page = self.client.get(reverse("ib_plans"))
        self.assertContains(page, "Gold")
        post = {"plans-TOTAL_FORMS": "1", "plans-INITIAL_FORMS": "1", "plans-MIN_NUM_FORMS": "0", "plans-MAX_NUM_FORMS": "1000", "plans-0-id": IBPlan.objects.get().pk,
                "plans-0-name": "Gold", "plans-0-description": "", "plans-0-per_lot": "9.5", "plans-0-deposit_percent": "0", "plans-0-cpa_amount": "0", "plans-0-cpa_min_deposit": "0",
                "plans-0-min_payout": "0", "plans-0-active": "on", "rates-TOTAL_FORMS": "0", "rates-INITIAL_FORMS": "0", "rates-MIN_NUM_FORMS": "0", "rates-MAX_NUM_FORMS": "1000"}
        self.client.post(reverse("ib_plans"), post)
        self.assertEqual(IBPlan.objects.get().per_lot, Decimal("9.50"))


class SearchableDropdownTests(TestCase):
    def test_every_page_loads_the_script_that_turns_long_lists_into_a_small_searchable_box(self):
        staff = make_owner(U.objects.create_user("owner", password="s" * 12, is_staff=True))
        self.client.force_login(staff)
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "js/searchselect.js")
        from django.contrib.staticfiles import finders
        path = finders.find("js/searchselect.js")
        self.assertTrue(path)
        text = open(path, encoding="utf-8").read()
        for needle in ("ss-list", "dispatchEvent(new Event('change'", "data-plain", "ArrowDown"):
            self.assertIn(needle, text)
