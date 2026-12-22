"""The staff IB list: filters, sorting, paging, the parent chain, the rebate rule and the download."""

import csv
import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import AuditLog, Client
from clients.tests import make_owner
from ib.models import IBPlan, IBProfile


@override_settings(CRM_MT5_FAKE="1")
class IBListTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True))
        self.client.force_login(self.owner)
        self.rule = IBPlan.objects.create(name="Standard", per_lot=Decimal("0"), auto_payout=False)

    def ib(self, name, parent=None, status="active", country="India", days_ago=0, plan=True):
        user = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), last_name="Partner", email=f"{name}@x.io")
        c = Client.objects.create(user=user, country=country, phone="+971500012345", kyc_status="approved")
        ib = IBProfile.objects.create(client=c, code=IBProfile.new_code(), status=status, plan=self.rule if plan else None, parent=parent, can_invite=True)
        IBProfile.objects.filter(pk=ib.pk).update(created_at=timezone.now() - timedelta(days=days_ago))
        return ib

    def codes(self, response):
        return [r["ib"].code for r in response.context["rows"]]

    def test_the_row_shows_contact_country_code_level_status_parent_chain_rule_and_utc_time(self):
        top = self.ib("topib", country="United Arab Emirates")
        mid = self.ib("midib", parent=top)
        low = self.ib("lowib", parent=mid)
        page = self.client.get(reverse("staff_ibs"))
        for text in ("midib@x.io", "+971500012345", "United Arab Emirates", top.code, "Top partner", "Sub-IB", "Active", "Standard", "Direct (No parent)",
                     "L2 &middot; Midib Partner", "L1 &middot; Topib Partner", "UTC", "Rows per page", "Download", "Clients &amp; money"):
            self.assertContains(page, text)
        self.assertEqual({r["ib"].code: r["depth"] for r in page.context["rows"]}, {top.code: 1, mid.code: 2, low.code: 3})

    def test_filters_by_status_level_rule_dates_and_search_including_code_and_phone(self):
        a = self.ib("anna", days_ago=1)
        b = self.ib("bob", status="suspended", days_ago=10)
        c = self.ib("cara", parent=a, plan=False, days_ago=2)
        other = IBPlan.objects.create(name="Gold", per_lot=Decimal("0"), auto_payout=False)
        IBProfile.objects.filter(pk=b.pk).update(plan=other)
        url = reverse("staff_ibs")
        self.assertEqual(self.codes(self.client.get(url, {"status": "suspended"})), [b.code])
        self.assertEqual(sorted(self.codes(self.client.get(url, {"level": "sub"}))), [c.code])
        self.assertEqual(sorted(self.codes(self.client.get(url, {"level": "top"}))), sorted([a.code, b.code]))
        self.assertEqual(self.codes(self.client.get(url, {"rule": str(other.pk)})), [b.code])
        self.assertEqual(self.codes(self.client.get(url, {"q": a.code})), [a.code])
        self.assertEqual(sorted(self.codes(self.client.get(url, {"q": "971500012"}))), sorted([a.code, b.code, c.code]))
        cut = (timezone.now() - timedelta(days=5)).date().isoformat()
        self.assertEqual(self.codes(self.client.get(url, {"date_to": cut})), [b.code])
        self.assertEqual(sorted(self.codes(self.client.get(url, {"date_from": cut, "date_to": "garbage"}))), sorted([a.code, c.code]))
        self.assertContains(self.client.get(url, {"q": "nobody"}), "No partner matches these filters")

    def test_newest_first_sortable_and_paged(self):
        made = [self.ib(f"p{i:02d}", days_ago=i) for i in range(20)]
        url = reverse("staff_ibs")
        first = self.client.get(url)
        self.assertEqual((len(first.context["rows"]), first.context["total"]), (15, 20))
        self.assertEqual(self.codes(first)[0], made[0].code)
        self.assertEqual(len(self.client.get(url, {"page": 2}).context["rows"]), 5)
        self.assertEqual(len(self.client.get(url, {"per": 50}).context["rows"]), 20)
        self.assertEqual(len(self.client.get(url, {"per": 3}).context["rows"]), 15)
        self.assertEqual(self.codes(self.client.get(url, {"sort": "name", "dir": "desc"}))[0], made[19].code)
        self.assertEqual(self.codes(self.client.get(url, {"sort": "registered", "dir": "asc"}))[0], made[19].code)
        self.assertEqual(len(self.client.get(url, {"sort": "x;drop", "page": "abc"}).context["rows"]), 15)

    def test_the_waiting_box_still_lists_every_waiting_partner_whatever_page_or_filter(self):
        for i in range(17):
            self.ib(f"old{i}", days_ago=30 + i)
        wait = self.ib("fresh", status="pending", days_ago=60)
        page = self.client.get(reverse("staff_ibs"), {"status": "active", "page": 2})
        self.assertEqual([r["ib"].pk for r in page.context["waiting"]], [wait.pk])
        self.assertContains(page, 'id="waiting-ibs"')

    def test_download_gives_the_filtered_list_as_csv_and_is_written_to_the_log(self):
        a = self.ib("anna")
        self.ib("bob", status="suspended")
        r = self.client.get(reverse("staff_ibs"), {"status": "active", "export": "1"})
        self.assertTrue(r["Content-Type"].startswith("text/csv"))
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        self.assertEqual(rows[0][:3], ["IB code", "Name", "Email"])
        self.assertEqual([row[0] for row in rows[1:]], [a.code])
        self.assertTrue(AuditLog.objects.filter(action="ibs_exported", actor=self.owner).exists())

    def test_only_money_staff_can_open_it_or_download(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("staff_ibs"), {"export": "1"}).status_code, 302)
        plain = Client.objects.create(user=get_user_model().objects.create_user("plain", password="p" * 12), country="India")
        self.client.force_login(plain.user)
        self.assertNotEqual(self.client.get(reverse("staff_ibs"), {"export": "1"}).status_code, 200)


@override_settings(CRM_MT5_FAKE="1")
class AddIBTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="s" * 12, is_staff=True))
        self.client.force_login(self.owner)
        self.rule = IBPlan.objects.create(name="Standard", per_lot=Decimal("0"), auto_payout=False)

    def add(self, **over):
        data = {"action": "add_ib", "first_name": "Nora", "last_name": "Hale", "email": "Nora@X.io", "phone": "+971 500000000", "country": "India",
                "ib_type": "individual", "status": "active", "plan": self.rule.pk, "notes": "met at expo"}
        data.update(over)
        return self.client.post(reverse("staff_ibs"), data)

    def test_the_page_has_an_add_button_and_the_popup_with_the_fields_of_the_old_crm(self):
        page = self.client.get(reverse("staff_ibs"))
        for text in ('data-add-ib', 'id="add-ib"', "First Name", "Last Name", "IB Type", "Individual", "Corporate", "Notes", "Create an IB."):
            self.assertContains(page, text)

    def test_staff_make_an_active_ib_in_one_step_with_a_client_record_and_a_rule(self):
        r = self.add()
        ib = IBProfile.objects.get()
        self.assertRedirects(r, reverse("staff_ib_detail", args=[ib.pk]))
        self.assertEqual((ib.status, ib.plan_id, ib.notes, ib.approved_by_id, ib.parent_id), ("active", self.rule.pk, "met at expo", self.owner.pk, None))
        c = ib.client
        self.assertEqual((c.user.email, c.user.username, c.phone, c.country, c.entity_type, c.onboarded_by_id), ("nora@x.io", "nora@x.io", "+971 500000000", "India", "individual", self.owner.pk))
        self.assertFalse(c.user.has_usable_password() and c.user.check_password(""))
        self.assertTrue(AuditLog.objects.filter(action="ib_created_by_staff", actor=self.owner).exists())

    def test_corporate_pending_and_suspended_and_a_sub_ib_under_a_parent(self):
        self.add(email="corp@x.io", ib_type="company", status="pending", plan="")
        self.assertEqual(IBProfile.objects.get(client__user__email="corp@x.io").client.entity_type, "company")
        self.assertEqual(IBProfile.objects.get(client__user__email="corp@x.io").status, "pending")
        self.add(email="sus@x.io", status="suspended", plan="")
        self.assertEqual(IBProfile.objects.get(client__user__email="sus@x.io").status, "suspended")
        top = IBProfile.objects.get(client__user__email="corp@x.io")
        top.status = "active"
        top.plan = self.rule
        top.save()
        self.add(email="kid@x.io", parent=top.pk, plan="")
        kid = IBProfile.objects.get(client__user__email="kid@x.io")
        self.assertEqual((kid.parent_id, kid.status, kid.plan_id), (top.pk, "active", None))          # a sub-IB keeps the rates its parent gave

    def test_bad_input_is_shown_in_the_popup_and_nothing_is_made(self):
        self.add()
        before = (IBProfile.objects.count(), get_user_model().objects.count())
        r = self.add()                                                                              # the same email again
        self.assertContains(r, "Someone with this email already exists")
        self.assertContains(r, 'data-open="1"')
        r = self.add(email="b@x.io", plan="")
        self.assertContains(r, "Choose a rebate rule")
        r = self.add(email="c@x.io", first_name="")
        self.assertEqual(r.status_code, 200)
        self.assertEqual((IBProfile.objects.count(), get_user_model().objects.count()), before)

    def test_only_money_staff_can_add(self):
        plain = Client.objects.create(user=get_user_model().objects.create_user("plain", password="p" * 12), country="India")
        self.client.force_login(plain.user)
        self.add(email="z@x.io")
        self.assertFalse(IBProfile.objects.exists())
