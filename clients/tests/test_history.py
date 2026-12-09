"""An account's history shows every trade and every money entry, and says who made the entry and when."""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.desk import move_money
from clients.models import Client, TradingAccount
from clients.tests import make_owner
from core.tests.test_access import PASSWORD, staff
from mt5.manager_service import DealInfo, _FAKE_ACCOUNTS
from mt5.models import MT5Group


@override_settings(CRM_MT5_FAKE="1")
class HistoryTests(TestCase):
    def setUp(self):
        saved = dict(_FAKE_ACCOUNTS)
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        self.owner = make_owner(get_user_model().objects.create_user("boss", first_name="Boss", password=PASSWORD, is_staff=True))
        user = get_user_model().objects.create_user("amy@x.io", password=PASSWORD, email="amy@x.io", first_name="Amy")
        self.amy = Client.objects.create(user=user, country="AE", kyc_status="approved")
        group = MT5Group.objects.create(name="real\\x", currency="USD")
        self.acc = TradingAccount.objects.create(client=self.amy, login=777, group=group, kind="live", leverage=100, currency="USD", backend="fake")
        _FAKE_ACCOUNTS[777] = {"name": "Amy", "email": "", "group": "real\\x", "leverage": 100, "balance": 1000.0, "credit": 0.0, "deals": []}
        _FAKE_ACCOUNTS[888] = {"name": "Not in CRM", "email": "", "group": "real\\x", "leverage": 100, "balance": 500.0, "credit": 0.0, "deals": []}

    def deal(self, login, ticket, action, profit=0.0, **kw):
        _FAKE_ACCOUNTS[login]["deals"].append(DealInfo(ticket=ticket, time=int(time.time()) - 60, action=action, entry=kw.pop("entry", 0), symbol=kw.pop("symbol", ""),
                                                       volume_lots=kw.pop("lots", 0.0), price=1.2, profit=profit, swap=0.0, commission=kw.pop("commission", 0.0),
                                                       comment=kw.pop("comment", ""), **kw))

    def test_credit_shows_who_when_and_outside_entries_say_so(self):
        move_money(777, "add_credit", Decimal("50"), reference="Promo 12", note="", method="internal", actor=self.owner)
        self.deal(777, 9001, 3, 25.0, comment="typed in MT5", dealer=4242)               # added directly in MT5 Manager
        self.deal(777, 9002, 0, symbol="EURUSD", lots=0.5)
        self.deal(777, 9003, 1, 12.5, symbol="EURUSD", lots=0.5, entry=1, commission=-2.0)
        self.client.force_login(self.owner)
        page = self.client.get(reverse("account_desk", args=[777]) + "?days=7")
        self.assertContains(page, "Credit added")
        self.assertContains(page, "Boss (CRM)")
        self.assertContains(page, "Promo 12")
        self.assertContains(page, "MT5 Manager, login 4242")
        self.assertContains(page, "outside the CRM")
        self.assertContains(page, "EURUSD")
        history = page.context["history"]
        self.assertEqual((history["sum"]["credit_added"], history["sum"]["closed"], history["sum"]["net"]), (75.0, 1, 10.5))

    def test_a_login_that_is_not_a_crm_client_and_the_client_account_page_both_work(self):
        self.deal(888, 9100, 2, 200.0)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("account_desk", args=[888])), "Deposit")
        self.assertContains(self.client.get(reverse("staff_account_detail", args=[self.acc.pk])), "Balance, credit and trade history")

    def test_csv_is_safe_and_support_staff_can_look_but_not_change(self):
        self.deal(777, 9200, 3, 5.0, comment="=HYPERLINK(1)")
        self.client.force_login(self.owner)
        out = self.client.get(reverse("account_desk", args=[777]) + "?csv=money").content.decode()
        self.assertIn("'=HYPERLINK(1)", out)
        self.client.force_login(staff("Support"))
        self.assertEqual(self.client.get(reverse("staff_account_detail", args=[self.acc.pk])).status_code, 200)
        self.assertNotEqual(self.client.get(reverse("account_desk", args=[777])).status_code, 200)

    def test_symbols_by_group_page(self):
        group = MT5Group.objects.get(name="real\\x")
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("symbol_groups")), "real\\x")
        self.assertEqual(self.client.get(reverse("symbol_groups") + f"?group={group.pk}").status_code, 200)
        self.assertEqual(self.client.get(reverse("symbol_groups") + f"?group={group.pk}&csv=1").status_code, 200)
