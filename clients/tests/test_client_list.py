"""The staff Clients page: columns, filters, sorting, paging and the download."""

import csv
import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import AuditLog, Client, TradingAccount
from clients.tests import make_owner
from ib.models import IBPlan, IBProfile
from mt5.models import MT5Group


@override_settings(CRM_MT5_FAKE="1")
class ClientListTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True, first_name="Boss"))
        self.client.force_login(self.owner)

    def person(self, name, country="India", kyc="approved", kind="individual", owner=None, phone="+919876543210", days_ago=0, ib=None):
        user = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), last_name="Test", email=f"{name}@x.io")
        c = Client.objects.create(user=user, country=country, kyc_status=kyc, entity_type=kind, owner=owner, phone=phone, referred_by=ib)
        Client.objects.filter(pk=c.pk).update(created_at=timezone.now() - timedelta(days=days_ago))
        return c

    def ib(self, name, parent=None, plan="Standard"):
        c = self.person(name)
        rule, _ = IBPlan.objects.get_or_create(name=plan, defaults={"per_lot": Decimal("0"), "auto_payout": False})
        return IBProfile.objects.create(client=c, code=IBProfile.new_code(), status="active", plan=rule, parent=parent, can_invite=True)

    def names(self, response):
        return [c.user.username for c in response.context["page"]]

    def test_the_row_shows_contact_info_country_login_status_ib_chain_rule_and_utc_time(self):
        top = self.ib("topib")
        sub = self.ib("subib", parent=top, plan="Gold rule")
        c = self.person("mia", country="United Arab Emirates", ib=sub)
        group = MT5Group.objects.create(name="demo\\live1")
        TradingAccount.objects.create(client=c, login=250159, kind="live", status="active", group=group, leverage=100)
        direct = self.person("dan", kyc="pending")
        page = self.client.get(reverse("staff_clients"))
        for text in ("mia@x.io", "+919876543210", "United Arab Emirates", "250159", "Approved", "Pending review", "L1 &middot; Topib Test", "L2 &middot; Subib Test",
                     "Gold rule", "Direct (No IB)", "UTC", "Rows per page", "Download"):
            self.assertContains(page, text)
        self.assertEqual(page.context["total"], 4)
        self.assertEqual(self.client.get(reverse("staff_client_detail", args=[direct.pk])).status_code, 200)

    def test_filters_by_status_type_sales_dates_and_search_including_phone_and_login(self):
        sales = get_user_model().objects.create_user("sally", password="p" * 12, is_staff=True, first_name="Sally")
        a = self.person("anna", kyc="approved", owner=sales, days_ago=1)
        b = self.person("bob", kyc="pending", kind="company", days_ago=10, phone="+971555000111")
        group = MT5Group.objects.create(name="demo\\live1")
        TradingAccount.objects.create(client=b, login=777001, kind="live", status="active", group=group, leverage=100)
        url = reverse("staff_clients")
        self.assertEqual(self.names(self.client.get(url, {"kyc": "pending"})), ["bob"])
        self.assertEqual(self.names(self.client.get(url, {"kind": "company"})), ["bob"])
        self.assertEqual(self.names(self.client.get(url, {"owner": str(sales.pk)})), ["anna"])
        self.assertEqual(self.names(self.client.get(url, {"date_from": (timezone.now() - timedelta(days=3)).date().isoformat()})), ["anna"])
        self.assertEqual(self.names(self.client.get(url, {"date_to": (timezone.now() - timedelta(days=3)).date().isoformat()})), ["bob"])
        self.assertEqual(self.names(self.client.get(url, {"q": "971555000"})), ["bob"])
        self.assertEqual(self.names(self.client.get(url, {"q": "777001"})), ["bob"])
        self.assertEqual(self.names(self.client.get(url, {"q": "nobody"})), [])
        self.assertContains(self.client.get(url, {"q": "nobody"}), "No client matches these filters")
        self.assertContains(self.client.get(url), "Sally")                                      # the Sales filter lists people who own clients

    def test_newest_first_by_default_sortable_and_paged_with_a_page_size(self):
        for i in range(20):
            self.person(f"c{i:02d}", days_ago=i)
        url = reverse("staff_clients")
        first = self.client.get(url)
        self.assertEqual((len(first.context["page"]), first.context["total"]), (15, 20))
        self.assertEqual(self.names(first)[0], "c00")
        self.assertEqual(len(self.client.get(url, {"page": 2}).context["page"]), 5)
        self.assertEqual(len(self.client.get(url, {"per": 25}).context["page"]), 20)
        self.assertEqual(len(self.client.get(url, {"per": 7}).context["page"]), 15)            # only the listed sizes
        self.assertEqual(self.names(self.client.get(url, {"sort": "name", "dir": "asc"}))[0], "c00")
        self.assertEqual(self.names(self.client.get(url, {"sort": "name", "dir": "desc"}))[0], "c19")
        self.assertEqual(self.names(self.client.get(url, {"sort": "registered", "dir": "asc"}))[0], "c19")
        self.assertEqual(len(self.client.get(url, {"sort": "nonsense;drop", "page": "abc"}).context["page"]), 15)   # bad input never breaks it
        self.assertContains(first, "page=2")

    def test_download_gives_the_filtered_list_as_csv_and_is_written_to_the_log(self):
        self.person("anna", kyc="approved")
        self.person("bob", kyc="pending")
        r = self.client.get(reverse("staff_clients"), {"kyc": "pending", "export": "1"})
        self.assertTrue(r["Content-Type"].startswith("text/csv"))
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        self.assertEqual(rows[0][:3], ["Client ID", "Name", "Email"])
        self.assertEqual([row[2] for row in rows[1:]], ["bob@x.io"])
        self.assertTrue(AuditLog.objects.filter(action="clients_exported", actor=self.owner).exists())

    def test_only_staff_can_open_it_or_download(self):
        self.client.logout()
        for params in ({}, {"export": "1"}):
            r = self.client.get(reverse("staff_clients"), params)
            self.assertEqual(r.status_code, 302)
        c = self.person("plain")
        self.client.force_login(c.user)
        self.assertNotEqual(self.client.get(reverse("staff_clients"), {"export": "1"}).status_code, 200)


@override_settings(CRM_MT5_FAKE="1")
class AssignDrawerTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True, first_name="Boss"))
        self.client.force_login(self.owner)
        self.rule = IBPlan.objects.create(name="Standard", per_lot=Decimal("0"), auto_payout=False)

    def person(self, name):
        user = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), last_name="T", email=f"{name}@x.io")
        return Client.objects.create(user=user, country="India", kyc_status="approved")

    def ib(self, name, status="active"):
        return IBProfile.objects.create(client=self.person(name), code=IBProfile.new_code(), status=status, plan=self.rule, can_invite=True)

    def test_the_list_has_the_assign_button_and_the_drawer_with_the_ibs_and_the_managers(self):
        top = self.ib("topib")
        self.ib("waiting", status="pending")
        c = self.person("mia")
        Client.objects.filter(pk=c.pk).update(referred_by=top)
        page = self.client.get(reverse("staff_clients"))
        for text in ("Assign IB / Sales", "data-assign", "Currently patched", "Rebate rule", top.code, "Search an IB by name or code", "Sales / account manager"):
            self.assertContains(page, text)
        self.assertNotContains(page, 'data-s="waiting')                                           # an IB that is not active cannot be picked
        self.assertContains(page, f'data-rule="Standard"')

    def test_assign_moves_the_client_under_the_ib_and_goes_back_to_the_list(self):
        ib, c = self.ib("topib"), self.person("mia")
        r = self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "assign_ib", "ib": ib.pk, "next": reverse("staff_clients") + "?per=25"}, follow=True)
        c.refresh_from_db()
        self.assertEqual(c.referred_by_id, ib.pk)
        self.assertEqual(r.redirect_chain[-1][0], reverse("staff_clients") + "?per=25")
        self.assertContains(r, f"Now under IB {ib.code}, rebate rule Standard")
        self.assertTrue(AuditLog.objects.filter(action="ib_client_assigned", client=c).exists())
        again = self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "assign_ib", "ib": ib.pk}, follow=True)
        self.assertContains(again, "already")
        sus = self.ib("sus", status="suspended")
        self.assertContains(self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "assign_ib", "ib": sus.pk}, follow=True), "must be active")
        self.assertContains(self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "assign_ib", "ib": 99999}, follow=True), "Choose an IB")

    def test_assign_sets_and_clears_the_account_manager(self):
        c = self.person("mia")
        sales = get_user_model().objects.create_user("sally", password="p" * 12, is_staff=True, first_name="Sally")
        from django.contrib.auth.models import Group
        sales.groups.add(Group.objects.get_or_create(name="Sales")[0])
        r = self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "set_manager", "manager": sales.pk}, follow=True)
        c.refresh_from_db()
        self.assertEqual(c.owner_id, sales.pk)
        self.assertContains(r, "Account manager: Sally")
        self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "set_manager", "manager": ""})
        c.refresh_from_db()
        self.assertIsNone(c.owner_id)
        self.assertContains(self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "set_manager", "manager": "99999"}, follow=True), "Choose a team member")

    def test_only_the_right_roles_can_use_it_and_get_is_refused(self):
        ib, c = self.ib("topib"), self.person("mia")
        self.assertEqual(self.client.get(reverse("staff_client_assign", args=[c.pk])).status_code, 405)
        sales = get_user_model().objects.create_user("sales1", password="p" * 12, is_staff=True)
        from django.contrib.auth.models import Group
        sales.groups.add(Group.objects.get_or_create(name="Sales")[0])
        self.client.force_login(sales)
        page = self.client.get(reverse("staff_clients"))
        self.assertNotContains(page, 'id="assign-dlg"')                                          # a sales person sees no drawer: neither IB nor manager is theirs to change
        self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "assign_ib", "ib": ib.pk})
        self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "set_manager", "manager": sales.pk})
        c.refresh_from_db()
        self.assertEqual((c.referred_by_id, c.owner_id), (None, None))
        self.client.logout()
        self.assertEqual(self.client.post(reverse("staff_client_assign", args=[c.pk]), {"action": "assign_ib", "ib": ib.pk}).status_code, 302)
