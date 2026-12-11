"""Clients go under an IB from the IB page (found by user ID, client ID, email or MT5 login), from the client page or when staff
create them, and their live accounts move into the IB's group in the same step."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, TradingAccount
from clients.services import open_account
from core.models import ensure_roles
from ib.models import IBSpreadOption
from ib.tests import test_spread as spread_tests
from ib.tests.test_spread import BS
from mt5.manager_service import _FAKE_ACCOUNTS


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class AssignAndSearchTests(TestCase):
    _add_option = spread_tests.IBSpreadTests._add_option              # borrow the spread tests' set-up, not their tests

    def setUp(self):
        spread_tests.IBSpreadTests.setUp(self)
        self._add_option()
        self.option = IBSpreadOption.objects.get()
        self.ib.spread_option = self.option
        self.ib.save(update_fields=["spread_option"])
        u = get_user_model().objects.create_user("walkin", password="p" * 12, email="walk@x.io", first_name="Walk")
        self.walkin = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.acc, _ = open_account(self.walkin, self.mapping, self.lev, "live", actor=self.staff)      # no IB yet: normal group
        self.assertEqual(self.acc.group, self.mapping.group)
        self.client.force_login(self.staff)

    def add(self, find_by, value):
        return self.client.post(reverse("staff_ib_detail", args=[self.ib.pk]), {"action": "add_client", "find_by": find_by, "value": value}, follow=True)

    def test_add_a_client_by_user_id_and_their_account_moves(self):
        r = self.add("user_id", str(self.walkin.user_id))
        self.assertContains(r, f"is now under {self.ib.code}")
        self.assertContains(r, f"1 live account(s) moved into {self.option.group.name}")
        self.walkin.refresh_from_db(); self.acc.refresh_from_db()
        self.assertEqual(self.walkin.referred_by, self.ib)
        self.assertEqual(self.acc.group, self.option.group)
        self.assertEqual(_FAKE_ACCOUNTS[self.acc.login]["group"], self.option.group.name)        # on MT5 too

    def test_found_by_client_id_email_or_login_and_a_wrong_value_is_refused(self):
        for find_by, value in (("client_id", f"#{self.walkin.pk}"), ("email", "WALK@x.io"), ("login", str(self.acc.login))):
            self.walkin.ib_assignments.all().delete()
            Client.objects.filter(pk=self.walkin.pk).update(referred_by=None)
            self.add(find_by, value)
            self.walkin.refresh_from_db()
            self.assertEqual(self.walkin.referred_by, self.ib, find_by)
        r = self.add("user_id", "999999")
        self.assertContains(r, "No client found")

    def test_the_client_page_assignment_moves_the_accounts_too(self):
        self.client.post(reverse("staff_client_detail", args=[self.walkin.pk]), {"action": "assign_ib", "ib": self.ib.pk})
        self.acc.refresh_from_db()
        self.assertEqual(self.acc.group, self.option.group)

    def test_staff_search_finds_a_client_by_id(self):
        for q in (str(self.walkin.pk), f"#{self.walkin.user_id}"):
            r = self.client.get(reverse("staff_search"), {"q": q})
            self.assertIn(self.walkin, r.context["clients"], q)

    def test_staff_create_a_client_under_an_ib_in_one_step(self):
        r = self.client.get(reverse("staff_new_client"))
        self.assertContains(r, "Partner (IB), optional")
        self.client.post(reverse("staff_new_client"), {"entity_type": "individual", "first_name": "New", "last_name": "One", "email": "new1@x.io",
                                                       "phone": "+971500000001", "country": "United Arab Emirates", "partner": self.ib.pk})
        c = Client.objects.get(user__email="new1@x.io")
        self.assertEqual(c.referred_by, self.ib)
        account, _ = open_account(Client.objects.filter(pk=c.pk).update(kyc_status="approved") and Client.objects.get(pk=c.pk), self.mapping, self.lev, "live", actor=self.staff)
        self.assertEqual(account.group, self.option.group)                                      # its first account opens in the IB's group

    def test_sales_create_clients_without_the_ib_choice(self):
        ensure_roles()
        sam = get_user_model().objects.create_user("sam", password="s" * 12, is_staff=True)
        sam.groups.add(Group.objects.get(name="Sales"))
        self.client.force_login(sam)
        self.assertNotContains(self.client.get(reverse("staff_new_client")), "Partner (IB), optional")
