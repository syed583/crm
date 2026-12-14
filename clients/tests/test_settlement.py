"""Settlement: only the ticked people, a reference with CR / DR and the admin's number, never more out than is free."""

from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import override_settings
from django.urls import reverse

from clients.models import ServerOperation, Transaction
from clients.tests.test_desk import Base
from core.models import ensure_roles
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
        self.settler = person("sam", "Settlement")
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

    def test_only_the_owner_and_the_ticked_people_get_in(self):
        for who in (person("fin", "Finance"), person("adm", "Admin"), person("sup", "Support")):
            self.client.force_login(who)
            self.assertEqual(self.client.get(self.url).status_code, 403, who.username)
            self.assertNotContains(self.client.get(reverse("dashboard")), self.url)
            self.client.post(self.url, {"login": 555, "way": "cr", "amount": "10", "reference": "r"})
        self.client.force_login(self.amy.user)
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(_FAKE_ACCOUNTS[555]["balance"], 100.0)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertContains(self.client.get(reverse("dashboard")), self.url)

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

    def test_a_finance_person_who_is_also_ticked_keeps_their_other_pages(self):
        both = person("both", "Finance", "Settlement")
        self.client.force_login(both)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        dash = self.client.get(reverse("dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, self.url)

    def test_the_owner_gives_and_takes_the_permission_in_team_and_access(self):
        sam = person("fay", "Finance")
        self.client.force_login(self.owner)
        url = reverse("staff_users")
        self.client.post(url, {"action": "roles", "user_id": sam.pk, "roles": ["Finance"], "settlement": "on", "active": "on"})
        self.assertEqual(sorted(sam.groups.values_list("name", flat=True)), ["Finance", "Settlement"])
        self.client.post(url, {"action": "roles", "user_id": sam.pk, "roles": ["Finance"], "active": "on"})
        self.assertEqual(list(sam.groups.values_list("name", flat=True)), ["Finance"])
        self.client.post(url, {"action": "create", "username": "new1", "role": "Settlement"})
        made = get_user_model().objects.get(username="new1")
        self.assertEqual(list(made.groups.values_list("name", flat=True)), ["Settlement"])
        self.assertContains(self.client.get(url), "can use the Settlement page and nothing else")
