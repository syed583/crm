"""Account desk for any login, references on credit, and automatic crediting from a payment gateway."""

import hashlib
import hmac
import json
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.desk import move_money
from clients.models import Client, GatewayPayment, ServerOperation, TradingAccount, Transaction
from clients.services import AccountRuleError, request_transaction
from clients.tests import make_owner
from mt5.manager_service import ManagerServiceError, FakeManagerService, _FAKE_ACCOUNTS
from mt5.models import LeverageOption, MT5Group


class Base(TestCase):
    def setUp(self):
        saved = dict(_FAKE_ACCOUNTS)
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        self.owner = make_owner(get_user_model().objects.create_user("o", password="p" * 12, is_staff=True))
        user = get_user_model().objects.create_user("amy@x.io", password="p" * 12, email="amy@x.io", first_name="Amy")
        self.amy = Client.objects.create(user=user, country="AE", kyc_status="approved")
        group = MT5Group.objects.create(name="real\\x", currency="USD")
        self.account = TradingAccount.objects.create(client=self.amy, login=777, group=group, kind="live", leverage=100, currency="USD", backend="fake")
        for login in (777, 555):        # 555 exists on the server only
            _FAKE_ACCOUNTS[login] = {"name": f"n{login}", "email": "", "group": "real\\x", "leverage": 100, "balance": 100.0, "credit": 20.0, "deals": []}

    def do(self, login, action, amount, reference="slip 1"):
        return move_money(login, action, Decimal(amount), reference=reference, note="", method="bank", actor=self.owner)


@override_settings(CRM_MT5_FAKE="1")
class DeskTests(Base):
    def test_any_login_with_reference_and_limits(self):
        self.do(555, "add_balance", "50")
        self.do(555, "add_credit", "5", "promo A")
        self.assertEqual((_FAKE_ACCOUNTS[555]["balance"], _FAKE_ACCOUNTS[555]["credit"]), (150.0, 25.0))
        self.assertEqual([(o.action, o.reference) for o in ServerOperation.objects.order_by("id")], [("add_balance", "slip 1"), ("add_credit", "promo A")])
        for action, amount, why in (("remove_balance", "200", "can be taken out"), ("remove_credit", "26", "of credit"), ("add_balance", "0", "more than zero")):
            with self.assertRaisesMessage(AccountRuleError, why):
                self.do(555, action, amount)
        with self.assertRaisesMessage(AccountRuleError, "reference"):
            self.do(555, "add_balance", "1", reference="  ")
        with self.assertRaisesMessage(AccountRuleError, "no account"):
            self.do(999, "add_balance", "1")

    def test_client_account_goes_into_the_normal_records(self):
        self.do(777, "add_credit", "10", "CR-42")
        tx = Transaction.objects.get()
        self.assertEqual((tx.type, tx.reference, tx.client), ("credit_in", "CR-42", self.amy))
        self.assertIn("CR-42", _FAKE_ACCOUNTS[777]["deals"][-1].comment)
        self.assertFalse(ServerOperation.objects.exists())

    def test_page_works_once_per_form_and_edits(self):
        LeverageOption.objects.create(value=200)
        self.client.force_login(self.owner)
        url = reverse("account_desk", args=[555])
        nonce = self.client.get(url).context["nonce"]
        post = {"do": "money", "nonce": nonce, "action": "add_balance", "amount": "25", "reference": "r"}
        self.client.post(url, post)
        self.client.post(url, post)                                   # refresh / double click
        self.assertEqual(_FAKE_ACCOUNTS[555]["balance"], 125.0)
        nonce = self.client.get(url).context["nonce"]
        self.client.post(url, {"do": "edit", "nonce": nonce, "name": "New Name", "email": "n@x.io", "phone": "", "country": "AE", "leverage": "200"})
        self.assertEqual((_FAKE_ACCOUNTS[555]["name"], _FAKE_ACCOUNTS[555]["leverage"]), ("New Name", 200))
        self.client.force_login(self.amy.user)
        self.assertNotEqual(self.client.get(url).status_code, 200)

    def test_credit_needs_a_reference_on_the_client_page(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("staff_post_transaction", args=[self.amy.pk]),
                         {"tx-account": self.account.pk, "tx-type": "credit_in", "tx-amount": "5", "tx-method": "internal", "tx-reference": ""})
        self.assertFalse(Transaction.objects.exists())


@override_settings(CRM_MT5_FAKE="1")
class GatewayTests(Base):
    def setUp(self):
        super().setUp()
        self.tx = request_transaction(self.amy, self.account, "deposit", Decimal("40"), method="card", actor=self.amy.user)
        env = mock.patch.dict("os.environ", {"PAYMENT_WEBHOOK_SECRET": "s3cret"})
        env.start()
        self.addCleanup(env.stop)

    def notify(self, payment_id="p1", amount="40.00", sign=True, **extra):
        body = json.dumps({"payment_id": payment_id, "reference": f"DEP-{self.tx.pk}", "amount": amount, "currency": "USD", "status": "paid", **extra})
        signature = hmac.new(b"s3cret", body.encode(), hashlib.sha256).hexdigest() if sign else "x"
        return self.client.post(reverse("gateway_notify"), body, content_type="application/json", HTTP_X_SIGNATURE=signature)

    def balance(self):
        return _FAKE_ACCOUNTS[777]["balance"]

    def test_credited_once(self):
        self.assertEqual(self.notify(sign=False).status_code, 403)
        self.assertEqual(self.notify(status="pending").json()["result"], "ignored: not paid")
        self.assertEqual(self.balance(), 100.0)
        self.assertEqual(self.notify().json()["result"], "credited")
        self.assertEqual(self.notify().json()["result"], "already received")
        self.assertEqual(self.notify(payment_id="p2").json()["result"], "received, waiting for staff")
        self.assertEqual(self.balance(), 140.0)

    def test_wrong_amount_waits_for_staff(self):
        self.assertEqual(self.notify(amount="400.00").json()["result"], "received, waiting for staff")
        self.assertEqual(self.balance(), 100.0)
        self.assertIn("differs", GatewayPayment.objects.get().problem)

    def test_mt5_failure_keeps_it_in_the_queue(self):
        with mock.patch.object(FakeManagerService, "balance_operation", side_effect=ManagerServiceError("down")):
            self.assertEqual(self.notify().json()["result"], "received, waiting for staff")
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.status, "pending")
        self.assertIn("PAID at gateway", self.tx.staff_note)

    def test_off_without_a_secret(self):
        with mock.patch.dict("os.environ", {"PAYMENT_WEBHOOK_SECRET": ""}):
            self.assertEqual(self.notify().status_code, 404)


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class CreditOutTests(Base):
    """Credit given to a client can be taken back from the admin panel, on MT5 and in the CRM records."""

    def post(self, action, amount, reference):
        url = reverse("account_desk", args=[777])
        nonce = self.client.get(url).context["nonce"]
        return self.client.post(url, {"do": "money", "nonce": nonce, "action": action, "amount": amount, "reference": reference}, follow=True)

    def test_add_then_remove_credit_from_the_account_desk(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("account_desk", args=[777]))
        self.assertContains(page, "Remove credit")
        self.post("add_credit", "10", "CR-1 promo")
        self.assertEqual(_FAKE_ACCOUNTS[777]["credit"], 30.0)
        r = self.post("remove_credit", "10", "CR-1 undo")
        self.assertContains(r, "Remove credit of 10")
        self.assertEqual(_FAKE_ACCOUNTS[777]["credit"], 20.0)                                   # back on MT5
        out = Transaction.objects.get(type="credit_out")
        self.assertEqual((out.status, out.amount, out.reference, out.client), ("completed", Decimal("10.00"), "CR-1 undo", self.amy))
        self.assertIn("CR-1 undo", _FAKE_ACCOUNTS[777]["deals"][-1].comment)                    # MT5 history shows the reference
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_credit, 20.0)                                       # the CRM shows the new credit
        r = self.post("remove_credit", "25", "too much")
        self.assertContains(r, "holds only 20.00 of credit")
        self.assertEqual(_FAKE_ACCOUNTS[777]["credit"], 20.0)
