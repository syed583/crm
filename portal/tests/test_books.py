from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.services import open_account
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_POSITIONS, PositionInfo
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class BooksTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.book, self.m.open_for_new_accounts = "live", "B", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("alice", password="p" * 12, first_name="Alice", email="a@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.acc, _ = open_account(self.c, self.m, lev, "live", actor=self.staff)
        _FAKE_POSITIONS[self.acc.login] = [PositionInfo(ticket=1, symbol="EURUSD", side="buy", volume_lots=2.0, price_open=1.1, price_current=1.11,
                                                        profit=150.0, swap=0, opened_at=0, login=self.acc.login)]
        self.client.force_login(self.staff)

    def tearDown(self):
        _FAKE_POSITIONS.clear()

    def test_non_usd_accounts_excluded_from_usd_totals(self):
        from mt5.models import MT5Group
        cnt_group = MT5Group.objects.get(name=SAMPLE["groups"][3]["name"])  # currency CNT in the sample
        cnt_group.account_count = 1
        cnt_group.save()
        m = GroupMapping.objects.get(group=cnt_group)
        m.kind, m.open_for_new_accounts = "live", True
        m.save()
        other_user = get_user_model().objects.create_user("cnt", password="p" * 12)
        c2 = Client.objects.create(user=other_user, country="CN", kyc_status="approved")
        acc2, _ = open_account(c2, m, LeverageOption.objects.first(), "live", actor=self.staff)
        from clients.services import staff_post_transaction
        from decimal import Decimal
        staff_post_transaction(acc2, "deposit", Decimal("10000"), method="bank", reference="", note="", actor=self.staff)
        d = self.client.get(reverse("live_pnl_json"), {"scope": "crm"}).json()
        self.assertEqual(d["totals"]["balance"], 0.0)  # the 10,000 CNT balance is not in the USD total
        self.assertEqual(d["other_currencies"][0]["currency"], "CNT")
        self.assertEqual(d["other_currencies"][0]["balance"], 10000.0)
        r = self.client.get(reverse("client_accounts"))
        self.assertEqual(r.context["totals"]["balance"], 0.0)
        self.assertIn("CNT", r.context["other_currencies"])

    def test_client_accounts_report(self):
        from decimal import Decimal
        from clients.services import staff_post_transaction
        staff_post_transaction(self.acc, "deposit", Decimal("300"), method="bank", reference="", note="", actor=self.staff)
        r = self.client.get(reverse("client_accounts"), {"live": "1"})
        self.assertEqual(r.status_code, 200)
        row = r.context["rows"][0]
        self.assertEqual((row["deposits"], row["balance"], row["floating"], row["positions"]), (300.0, 300.0, 150.0, 1))
        self.assertEqual(row["client_result"], 150.0)  # equity 450 (fake equity = balance + credit; floating not in fake equity) - 0 - 300
        self.assertEqual(r.context["totals"]["floating"], 150.0)

    def test_live_pnl_feed(self):
        self.assertEqual(self.client.get(reverse("live_pnl")).status_code, 200)
        d = self.client.get(reverse("live_pnl_json"), {"scope": "crm"}).json()
        self.assertEqual(d["totals"]["floating"], 150.0)
        self.assertEqual(d["rows"][0]["login"], self.acc.login)
        self.assertEqual(d["rows"][0]["positions"], 1)
        self.assertEqual(d["positions"][0]["symbol"], "EURUSD")
        d = self.client.get(reverse("live_pnl_json"), {"scope": "all"}).json()
        self.assertEqual(d["totals"]["accounts"], 1)
        d = self.client.get(reverse("live_pnl_json"), {"scope": "everyone"}).json()
        self.assertGreaterEqual(d["totals"]["accounts"], 1)
        self.assertIn(self.acc.login, [r["login"] for r in d["rows"]])
        d = self.client.get(reverse("live_pnl_json"), {"scope": "group", "group": self.m.group.name}).json()
        # the fake backend keeps accounts from other test modules in the same group, so check membership not exact counts
        self.assertEqual(d["groups"][0]["floating"], 150.0)
        self.assertIn(self.acc.login, [r["login"] for r in d["rows"]])
        d = self.client.get(reverse("live_pnl_json"), {"scope": "folder", "group": "real"}).json()
        self.assertGreaterEqual(len(d["groups"]), 1)
        self.assertEqual(d["totals"]["floating"], 150.0)
        self.assertEqual(self.client.get(reverse("live_pnl"), {"scope": "group", "group": self.m.group.name}).status_code, 200)

    def test_live_pnl_reads_missing_positions_one_by_one(self):
        """If the group request leaves out an account's positions, the account's equity shows them: they are read on their own."""
        from unittest import mock
        from mt5.manager_service import FakeManagerService
        with mock.patch.object(FakeManagerService, "positions_in_group", lambda self, group: []):
            d = self.client.get(reverse("live_pnl_json"), {"scope": "everyone"}).json()
        row = next(r for r in d["rows"] if r["login"] == self.acc.login)
        self.assertEqual((row["positions"], row["floating"]), (1, 150.0))
        self.assertGreaterEqual(d["positions_reread"], 1)
        self.assertIn(self.acc.login, [p["login"] for p in d["positions"]])

    def test_live_pnl_floating_is_mt5s_own(self):
        """Floating P/L is equity minus balance and credit, so it always agrees with the equity shown."""
        d = self.client.get(reverse("live_pnl_json"), {"scope": "crm"}).json()
        row = d["rows"][0]
        self.assertEqual(row["floating"], round(row["equity"] - row["balance"] - row["credit"], 2))

    def test_summary_page(self):
        r = self.client.get(reverse("summary"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["totals"]["profit"], 150.0)
        self.assertEqual(r.context["rows"][0]["symbol"], "EURUSD")
        self.assertIn(self.m.group.name, [g for g, v in r.context["rows"][0]["groups"]])

    def test_client_reconcile_action(self):
        r = self.client.post(reverse("staff_client_detail", args=[self.c.pk]), {"action": "reconcile"}, follow=True)
        rows = r.context["reconcile"]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["ok"])
        self.assertContains(r, "match")
        # sales role cannot see books
        sales = get_user_model().objects.create_user("sales", password="s" * 12, is_staff=True)
        from django.contrib.auth.models import Group
        sales.groups.add(Group.objects.get(name="Sales"))
        self.client.force_login(sales)
        self.assertEqual(self.client.get(reverse("live_pnl")).status_code, 302)
