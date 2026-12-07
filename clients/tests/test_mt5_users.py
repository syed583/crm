from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import open_account
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class MT5UsersPageTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.live = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.live.kind, self.live.open_for_new_accounts = "live", True
        self.live.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("bob", password="p" * 12, first_name="Bob", last_name="K", email="b@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.acc, _ = open_account(self.c, self.live, self.lev, "live", actor=self.staff)
        self.client.force_login(self.staff)

    def test_lists_every_server_login_and_links_crm_clients(self):
        from django.core.cache import cache
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, str(self.acc.login))
        self.assertContains(r, "Bob")          # linked to the CRM client
        self.assertContains(r, "All MT5 accounts on the server")
        r = self.client.get(reverse("staff_mt5_users"), {"linked": "no"})
        self.assertNotContains(r, "Bob</a>")
        r = self.client.get(reverse("staff_mt5_users"), {"q": str(self.acc.login)})
        self.assertContains(r, str(self.acc.login))

    def test_clients_cannot_open_it(self):
        self.client.logout()
        self.client.force_login(self.c.user)
        self.assertEqual(self.client.get(reverse("staff_mt5_users")).status_code, 302)
