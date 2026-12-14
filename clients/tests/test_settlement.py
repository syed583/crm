"""Settlement: only the desk's own login, a reference with CR / DR and the admin's number, never more out than is free."""

from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.urls import reverse

from clients.models import ServerOperation, Transaction
from clients.tests.test_desk import Base
from core.models import ROLE_SETTLEMENT, TwoFactor, ensure_roles
from mt5.manager_service import FakeManagerService, ManagerServiceError, _FAKE_ACCOUNTS


def person(username, *groups):
    ensure_roles()
    u = get_user_model().objects.create_user(username, password="p" * 12, is_staff=True)
    for name in groups:
        u.groups.add(Group.objects.get(name=name))
    return u


@override_settings(CRM_MT5_FAKE="1")
class SettlementTests(Base):
    def setUp(self):
        super().setUp()
        self.settler = person("sam", ROLE_SETTLEMENT)
        self.client.force_login(self.settler)
        self.url = reverse("settlement")

    def send(self, login, way, amount, reference="slip 9", a_pct="10", **extra):
        nonce = self.client.get(self.url, {"login": login}).context["nonce"]
        data = {"nonce": nonce, "login": login, "way": way, "amount": amount, "reference": reference, "a_pct": a_pct, **extra}
        return self.client.post(self.url, data, follow=True), data

    def test_add_and_withdraw_on_a_client_account_with_the_reference_and_admin_number(self):
        page, _ = self.send(777, "cr", "50", "slip 9")
        self.assertContains(page, f"Settlement CR by #{self.settler.pk} slip 9")
        self.send(777, "dr", "30", "payout 12", note="paid in cash")
        self.assertEqual((_FAKE_ACCOUNTS[777]["balance"], _FAKE_ACCOUNTS[777]["credit"]), (120.0, 20.0))
        comments = [d.comment for d in _FAKE_ACCOUNTS[777]["deals"]]
        self.assertEqual(comments, [f"Settlement CR by #{self.settler.pk} slip 9"[:31], f"Settlement DR by #{self.settler.pk} payout 12"[:31]])
        txs = list(Transaction.objects.order_by("pk"))
        self.assertEqual([(t.type, t.method, t.requested_by) for t in txs],
                         [("deposit", "internal", self.settler), ("withdrawal", "internal", self.settler)])
        self.assertEqual(txs[0].reference, f"Settlement CR by #{self.settler.pk} slip 9")
        rows = list(ServerOperation.objects.order_by("pk"))
        self.assertEqual([(o.action, o.amount, o.actor, o.ok, o.ticket) for o in rows],
                         [("settle_cr", Decimal("50.00"), self.settler, True, txs[0].mt5_deal),
                          ("settle_dr", Decimal("30.00"), self.settler, True, txs[1].mt5_deal)])
        history = self.client.get(self.url).context["history"]
        self.assertEqual((history["total_cr"], history["total_dr"], history["net"]), (Decimal("50"), Decimal("30"), Decimal("20")))

    def test_a_login_that_is_not_a_crm_client_is_recorded_too(self):
        self.send(555, "cr", "5")
        self.assertEqual(_FAKE_ACCOUNTS[555]["balance"], 105.0)
        op = ServerOperation.objects.get()
        self.assertEqual((op.action, op.ok, op.actor), ("settle_cr", True, self.settler))
        self.assertTrue(op.ticket)
        self.assertFalse(Transaction.objects.exists())

    def test_refusals_move_nothing(self):
        for way, amount, reference, why in (("dr", "101", "r", "can be taken out"), ("cr", "0", "r", "more than zero"),
                                            ("cr", "-5", "r", "more than zero"), ("cr", "5", "   ", "settlement reference"),
                                            ("credit", "5", "r", "add or withdraw"), ("cr", "abc", "r", "as a number")):
            page, _ = self.send(555, way, amount, reference)
            self.assertContains(page, why)
        self.assertEqual(_FAKE_ACCOUNTS[555]["balance"], 100.0)
        for a_pct, why in (("", "Write the A-book %"), ("101", "from 0 to 100"), ("x", "not a percentage")):
            page, _ = self.send(555, "cr", "5", a_pct=a_pct)
            self.assertContains(page, why)
        self.assertEqual(_FAKE_ACCOUNTS[555]["balance"], 100.0)
        self.assertContains(self.client.get(self.url, {"login": 999}), "no account 999")

    def test_one_form_does_one_movement_and_only_for_the_login_on_the_screen(self):
        _, data = self.send(555, "cr", "10")
        self.client.post(self.url, data)                                       # refresh / double click
        self.assertEqual(_FAKE_ACCOUNTS[555]["balance"], 110.0)
        nonce = self.client.get(self.url, {"login": 555}).context["nonce"]
        self.client.post(self.url, {"nonce": nonce, "login": 777, "way": "cr", "amount": "10", "reference": "r", "a_pct": "0"})
        self.assertEqual(_FAKE_ACCOUNTS[777]["balance"], 100.0)
        self.client.post(self.url, {"login": 555, "way": "cr", "amount": "10", "reference": "r", "a_pct": "0"})      # no form at all
        self.assertEqual(_FAKE_ACCOUNTS[555]["balance"], 110.0)

    def test_an_mt5_refusal_is_kept_in_the_history_as_not_done(self):
        with mock.patch.object(FakeManagerService, "balance_operation", side_effect=ManagerServiceError("server said no")):
            for login in (555, 777):
                page, _ = self.send(login, "cr", "10")
                self.assertContains(page, "MT5 refused it")
        rows = ServerOperation.objects.all()
        self.assertEqual([(o.ok, o.ticket, "server said no" in o.error) for o in rows], [(False, None, True), (False, None, True)])
        self.assertEqual(self.client.get(self.url).context["history"]["total_cr"], 0)

    def test_no_crm_login_gets_in_not_even_the_owner(self):
        ask = reverse("settlement_login")
        for who in (self.owner, person("fin", "Finance"), person("adm", "Admin"), person("sup", "Support"), self.amy.user):
            self.client.force_login(who)
            for url in (self.url, reverse("book_sheet"), reverse("pl_sheet")):
                got = self.client.get(url)
                self.assertEqual((got.status_code, got["Location"].split("?")[0]), (302, ask), who.username)
            self.client.post(self.url, {"login": 555, "way": "cr", "amount": "10", "reference": "r", "a_pct": "0"})
            if who.is_staff:
                self.assertNotContains(self.client.get(reverse("dashboard")), f'href="{self.url}"')
        self.client.logout()
        self.assertEqual(self.client.get(self.url)["Location"], f"{ask}?next={self.url}")
        self.assertEqual(_FAKE_ACCOUNTS[555]["balance"], 100.0)

    def test_the_desk_login_page(self):
        self.client.logout()
        ask = reverse("settlement_login")
        self.assertContains(self.client.get(ask), "Settlement desk")
        got = self.client.post(ask, {"username": "sam", "password": "wrong-one"})
        self.assertContains(got, "Wrong username or password")
        fin = person("fin", "Finance")
        got = self.client.post(ask, {"username": "fin", "password": "p" * 12})       # a correct CRM login is not a desk login
        self.assertContains(got, "Wrong username or password")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertRedirects(self.client.post(ask, {"username": "sam", "password": "p" * 12, "next": "/clients/"}), self.url)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.settler.pk)
        page = self.client.get(self.url)
        self.assertContains(page, "Settlement desk")
        self.assertNotContains(page, 'class="sidebar"')
        self.assertRedirects(self.client.post(reverse("settlement_logout")), ask)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(fin.pk)

    def test_team_and_access_does_not_show_or_change_the_desk_login(self):
        self.client.force_login(self.owner)
        url = reverse("staff_users")
        TwoFactor.objects.create(user=self.settler, secret="JBSWY3DPEHPK3PXP")
        page = self.client.get(url)
        self.assertNotIn("sam", [r["user"].username for r in page.context["rows"]])
        self.assertNotContains(page, "Settlement only")
        for action in ("roles", "limits", "reset_2fa"):
            self.assertEqual(self.client.post(url, {"action": action, "user_id": self.settler.pk, "roles": ["Finance"], "active": "on"}).status_code, 404)
        self.assertEqual(list(self.settler.groups.values_list("name", flat=True)), [ROLE_SETTLEMENT])
        self.assertTrue(TwoFactor.objects.filter(user=self.settler).exists())
        self.client.post(url, {"action": "create", "username": "new1", "role": ROLE_SETTLEMENT})
        self.assertEqual(list(get_user_model().objects.get(username="new1").groups.values_list("name", flat=True)), ["Sales"])

    def run_command(self, *passwords, **options):
        with mock.patch("getpass.getpass", side_effect=list(passwords)):
            call_command("create_settlement_login", stdout=StringIO(), **options)

    def test_the_server_command_makes_the_one_desk_login(self):
        User = get_user_model()
        for typed, why in ((("Long-Desk-Pass-1", "Long-Desk-Pass-2"), "not the same"), (("12345678", "12345678"), "Choose another password")):
            with self.assertRaisesMessage(CommandError, why):
                self.run_command(*typed)
        self.assertFalse(User.objects.filter(username="STGmarketowner").exists())
        self.run_command("Long-Desk-Pass-1", "Long-Desk-Pass-1")
        desk = User.objects.get(username="STGmarketowner")
        self.assertEqual((desk.is_staff, desk.is_superuser, desk.check_password("Long-Desk-Pass-1")), (True, False, True))
        self.assertEqual(list(desk.groups.values_list("name", flat=True)), [ROLE_SETTLEMENT])
        self.assertFalse(self.settler.groups.exists())                          # there is one desk login
        self.run_command("Another-Desk-Pass-9", "Another-Desk-Pass-9")          # a new password for the same login
        desk.refresh_from_db()
        self.assertTrue(desk.check_password("Another-Desk-Pass-9"))
        with self.assertRaisesMessage(CommandError, "already a CRM or client login"):
            self.run_command("x", "x", username=self.owner.username)

    def test_a_settlement_only_login_reaches_that_page_and_nothing_else(self):
        for name in ("dashboard", "staff_clients", "staff_mt5_users", "staff_transactions", "live_pnl", "trade_costs", "notifications"):
            r = self.client.get(reverse(name))
            self.assertRedirects(r, self.url, fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("account_desk", args=[555])).status_code, 302)
        self.assertEqual(self.client.get(reverse("staff_users")).status_code, 302)
        self.assertEqual(self.client.get(reverse("notifications_count")).status_code, 403)       # a background check is not redirected
        page = self.client.get(self.url)
        self.assertContains(page, "Settlement history")
        for name in ("dashboard", "staff_clients", "telegram_page", "staff_search", "notifications"):
            self.assertNotContains(page, f'href="{reverse(name)}"')
        self.assertNotContains(page, reverse("notifications_count"))
