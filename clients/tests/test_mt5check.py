from django.contrib.auth import get_user_model
from clients.tests import make_owner
from django.test import TestCase, override_settings
from django.urls import reverse

from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

from clients.models import Client, TradingAccount
from clients.services import open_account, reconcile_all


@override_settings(CRM_MT5_FAKE="1")
class MT5CheckTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.live = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.live.kind, self.live.open_for_new_accounts = "live", True
        self.live.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("alice", password="p" * 12, first_name="Alice", last_name="T", email="a@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.acc, _ = open_account(self.c, self.live, self.lev, "live", actor=self.staff)
        self.client.force_login(self.staff)

    def test_check_known_login_matches(self):
        r = self.client.get(reverse("staff_mt5_check"), {"login": self.acc.login})
        self.assertContains(r, "has account")
        rows = r.context["check"]["rows"]
        self.assertTrue(all(x["same"] for x in rows if x["field"] in ("Login", "Group", "Leverage", "Name", "Email")))

    def test_check_unknown_login(self):
        r = self.client.get(reverse("staff_mt5_check"), {"login": 123})
        self.assertContains(r, "no account 123")

    def test_group_listing_and_attach(self):
        # an account that exists on MT5 but not in the CRM
        from mt5.manager_service import FakeManagerService
        extra = FakeManagerService().create_account(name="Outside Person", email="o@x.io", group=self.live.group.name, leverage=200)
        r = self.client.get(reverse("staff_mt5_check"), {"group": self.live.group.name})
        self.assertContains(r, "not in CRM")
        self.assertContains(r, str(extra.login))
        r = self.client.post(reverse("staff_mt5_attach"), {"login": extra.login, "client_id": self.c.pk}, follow=True)
        self.assertContains(r, f"Login {extra.login} attached")
        a = TradingAccount.objects.get(login=extra.login)
        self.assertEqual((a.client, a.leverage, a.group.name, a.backend), (self.c, 200, self.live.group.name, "fake"))
        r = self.client.post(reverse("staff_mt5_attach"), {"login": extra.login, "client_id": self.c.pk}, follow=True)
        self.assertContains(r, "already attached")

    def test_reconcile(self):
        res = reconcile_all()
        self.assertEqual((res["ok"], res["mismatch"], res["missing"]), (1, 0, 0))
        self.acc.leverage = 500
        self.acc.save()
        res = reconcile_all()
        self.assertEqual(res["mismatch"], 1)
        r = self.client.get(reverse("staff_mt5_reconcile"))
        self.assertContains(r, "mismatch")

    def test_clients_blocked(self):
        self.client.logout()
        self.client.login(username="alice", password="p" * 12)
        self.assertEqual(self.client.get(reverse("staff_mt5_check")).status_code, 302)
