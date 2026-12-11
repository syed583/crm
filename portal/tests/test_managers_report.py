"""Reports > Managers: per account manager, their clients, accounts and money, with the clients listed under them."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction
from clients.tests import make_owner
from core.models import ensure_roles
from mt5.importer import import_groups
from mt5.models import MT5Group
from mt5.tests.test_importer import SAMPLE

User = get_user_model()


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class ManagersReportTests(TestCase):
    def setUp(self):
        ensure_roles()
        import_groups(SAMPLE, "json")
        self.group = MT5Group.objects.get(name=SAMPLE["groups"][0]["name"])
        self.owner = make_owner(User.objects.create_user("boss", password="s" * 12, is_staff=True))
        self.rita = self.sales("rita", "Rita", "Rao")
        self.sam = self.sales("sam", "Sam", "Shah")
        self.a = self.person("anna", self.rita, kyc="approved")
        self.b = self.person("bilal", self.rita)
        self.c = self.person("chen", self.sam, kyc="approved")
        self.d = self.person("dora", None)                                   # no manager
        self.acc_a = self.account(self.a, 5001, "live", balance=1000.0, equity=1100.0, profit=100.0)
        self.account(self.a, 5002, "demo", balance=10000.0, equity=10000.0, profit=0.0)
        self.acc_c = self.account(self.c, 5003, "live", balance=500.0, equity=450.0, profit=-50.0)
        self.money(self.a, self.acc_a, "deposit", "300")
        self.money(self.a, self.acc_a, "deposit", "200")
        self.money(self.a, self.acc_a, "withdrawal", "50")
        self.money(self.c, self.acc_c, "deposit", "700")
        self.money(self.c, self.acc_c, "deposit", "999", status="pending")       # not completed: not counted
        self.money(self.a, self.acc_a, "deposit", "5000", method="internal")      # a move between own accounts: not counted

    def sales(self, username, first, last):
        u = User.objects.create_user(username, password="s" * 12, is_staff=True, first_name=first, last_name=last)
        u.groups.add(Group.objects.get(name="Sales"))
        return u

    def person(self, username, manager, kyc="pending"):
        u = User.objects.create_user(username, password="p" * 12, first_name=username.title(), email=f"{username}@x.io")
        return Client.objects.create(user=u, country="AE", owner=manager, kyc_status=kyc)

    def account(self, client, login, kind, balance, equity, profit):
        return TradingAccount.objects.create(client=client, login=login, group=self.group, kind=kind, leverage=100, backend="fake",
                                             last_balance=balance, last_equity=equity, last_profit=profit)

    def money(self, client, account, type_, amount, status="completed", method="bank"):
        return Transaction.objects.create(client=client, account=account, type=type_, amount=Decimal(amount), currency="USD", method=method,
                                          status=status, reviewed_at=timezone.now())

    def rows(self, r):
        return {m["name"]: m for m in r.context["managers"]}

    def test_owner_sees_every_manager_with_their_figures(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("reports_managers"), {"by": "crm"})
        self.assertEqual(r.status_code, 200)
        rows = self.rows(r)
        rita, sam, none = rows["Rita Rao"], rows["Sam Shah"], rows["No manager"]
        self.assertEqual((rita["client_count"], rita["verified"], rita["live"], rita["demo"]), (2, 1, 1, 1))
        self.assertEqual((rita["deposits"], rita["deposit_count"], rita["withdrawals"], rita["net"]), (Decimal("500"), 2, Decimal("50"), Decimal("450")))
        self.assertEqual((rita["balance"], rita["equity"], rita["floating"]), (1000.0, 1100.0, 100.0))          # live only, demo left out
        self.assertEqual((sam["deposits"], sam["deposit_count"], sam["floating"]), (Decimal("700"), 1, -50.0))   # pending not counted
        self.assertEqual(none["client_count"], 1)
        self.assertEqual(r.context["managers"][-1]["name"], "No manager")
        self.assertEqual(r.context["totals"]["deposits"], Decimal("1200"))
        self.assertEqual([x["client"].pk for x in rita["clients"]], [self.a.pk, self.b.pk])                # most deposits first
        self.assertContains(r, "Show 2 client")
        self.assertContains(r, "anna@x.io")
        self.assertContains(r, SAMPLE["groups"][0]["name"])                       # each client's accounts with their MT5 group

    def test_a_sales_manager_sees_only_their_own_clients(self):
        self.client.force_login(self.rita)
        r = self.client.get(reverse("reports_managers"))
        self.assertEqual(r.context["view"], "crm")                               # the MT5 view is for Owner and Finance
        self.assertEqual(list(self.rows(r)), ["Rita Rao"])
        self.assertEqual(self.client.get(reverse("reports_managers"), {"by": "mt5"}).context["view"], "crm")
        self.assertNotContains(r, "chen@x.io")
        self.assertNotContains(r, "dora@x.io")

    def test_csv_lists_every_client_under_its_manager(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("reports_managers"), {"csv": "1", "by": "crm"})
        text = r.content.decode()
        self.assertIn("manager,client,email", text)
        self.assertIn("Rita Rao,Anna,anna@x.io", text)
        self.assertIn("No manager,Dora,dora@x.io", text)

    def test_trading_volume_is_read_only_when_asked(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("reports_managers"), {"by": "crm"})
        self.assertFalse(r.context["with_volume"])
        self.assertContains(r, "Add trading volume")
        r = self.client.get(reverse("reports_managers"), {"volume": "1", "by": "crm"})
        self.assertTrue(r.context["with_volume"])
        self.assertContains(r, "Hide trading volume")

    def test_clients_cannot_open_it(self):
        self.client.force_login(self.a.user)
        self.assertNotEqual(self.client.get(reverse("reports_managers")).status_code, 200)


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class MT5ManagersReportTests(TestCase):
    r"""The manager is the folder of the MT5 group: real\MX\... is MX. Every real MT5 account counts; demo is left out."""

    def setUp(self):
        import time
        from django.core.cache import cache
        from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
        cache.clear()
        self.addCleanup(cache.clear)
        saved = dict(_FAKE_ACCOUNTS)                     # only this test's accounts on the fake MT5, whatever other tests left
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        now = int(time.time()) - 3600
        deal = lambda n, action, profit: DealInfo(ticket=n, time=now, action=action, entry=0, symbol="", volume_lots=0.0, price=0.0,
                                                   profit=profit, swap=0.0, commission=0.0, comment="")
        accounts = {
            771001: ("Mo One", r"real\MX\MX-A\MX-STD-USD-A", 900.0, 50.0, [deal(1, 2, 1000.0), deal(2, 2, -100.0), deal(3, 3, 50.0)]),
            771002: ("Mo Two", r"real\MX\MX-B\MX-RAW-USD-B", 300.0, 0.0, [deal(4, 2, 300.0), deal(5, 3, 20.0), deal(6, 3, -20.0)]),
            771003: ("Sa Three", r"real\SC\SC-A\SC-STD-USD-A", 75.0, 0.0, [deal(7, 2, 75.0)]),
            771004: ("Demo Dee", r"demo\CRM\STG-Demo", 10000.0, 0.0, [deal(8, 2, 10000.0)]),
        }
        for login, (name, group, balance, credit, deals) in accounts.items():
            _FAKE_ACCOUNTS[login] = {"name": name, "email": "", "group": group, "leverage": 100, "balance": balance, "credit": credit, "deals": deals}
            self.addCleanup(_FAKE_ACCOUNTS.pop, login, None)
        self.owner = make_owner(User.objects.create_user("boss", password="s" * 12, is_staff=True))
        self.client.force_login(self.owner)

    def test_the_owner_sees_mt5_managers_from_the_group_folder(self):
        r = self.client.get(reverse("reports_managers"))
        self.assertEqual(r.context["view"], "mt5")
        rows = {m["name"]: m for m in r.context["managers"]}
        self.assertNotIn("CRM", rows)                                            # the demo group is left out
        mx, sc = rows["MX"], rows["SC"]
        self.assertEqual((mx["account_count"], mx["group_count"]), (2, 2))
        self.assertEqual((mx["deposits"], mx["deposit_count"], mx["withdrawals"], mx["net"]), (1300.0, 2, 100.0, 1200.0))
        self.assertEqual((mx["credit_given"], mx["credit_removed"], mx["credit"]), (70.0, 20.0, 50.0))
        self.assertEqual((sc["account_count"], sc["deposits"]), (1, 75.0))
        self.assertEqual([m["name"] for m in r.context["managers"]][:2], ["MX", "SC"])   # most deposits first
        self.assertContains(r, "Show 2 accounts")
        self.assertContains(r, "Mo One")
        self.assertContains(r, r"real\MX\MX-A\MX-STD-USD-A")

    def test_csv_lists_every_account_under_its_mt5_manager(self):
        text = self.client.get(reverse("reports_managers"), {"csv": "1"}).content.decode()
        self.assertIn("MT5 manager,login,name,group", text)
        self.assertIn("MX,771001,Mo One", text)
        self.assertNotIn("771004", text)

    def test_the_manager_of_a_group(self):
        from portal.managers_report import mt5_manager
        self.assertEqual(mt5_manager(r"real\MX\MX-A\MX-STD-NETT-USD-A"), "MX")
        self.assertEqual(mt5_manager(r"real\B\std_Hedge"), "B")
        self.assertEqual(mt5_manager(r"real\stgmu\b2c\classic-usd"), "stgmu")
