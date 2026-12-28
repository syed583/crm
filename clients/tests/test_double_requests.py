"""A request can be decided once and sent once: a second approval, the payment gateway and a person at the same moment, a repeated page, too many in an hour."""

import hashlib
import hmac
import json
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from clients.models import Transaction
from clients.services import AccountRuleError, execute_transaction, reject_transaction, request_transaction
from clients.tests.test_desk import Base
from mt5.manager_service import _FAKE_ACCOUNTS


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class DoubleRequestTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def balance(self):
        return _FAKE_ACCOUNTS[777]["balance"]

    def pending(self, amount="40", type_="deposit"):
        return request_transaction(self.amy, self.account, type_, Decimal(amount), method="bank", actor=self.amy.user)

    # ---- two decisions on one request
    def test_a_second_approval_from_a_stale_page_moves_no_money(self):
        tx = self.pending()
        page_of_first, page_of_second = Transaction.objects.get(pk=tx.pk), Transaction.objects.get(pk=tx.pk)     # two staff, both saw "waiting"
        execute_transaction(page_of_first, actor=self.owner)
        self.assertEqual(self.balance(), 140.0)
        with self.assertRaises(AccountRuleError):
            execute_transaction(page_of_second, actor=self.owner)
        self.assertEqual(self.balance(), 140.0)                                  # the money moved once
        self.assertEqual(Transaction.objects.get(pk=tx.pk).status, "completed")

    def test_reject_after_approve_and_approve_after_reject_are_refused(self):
        tx = self.pending()
        stale = Transaction.objects.get(pk=tx.pk)
        execute_transaction(Transaction.objects.get(pk=tx.pk), actor=self.owner)
        with self.assertRaises(AccountRuleError):
            reject_transaction(stale, actor=self.owner, note="no")
        self.assertEqual(Transaction.objects.get(pk=tx.pk).status, "completed")
        other = self.pending("10")
        stale = Transaction.objects.get(pk=other.pk)
        reject_transaction(Transaction.objects.get(pk=other.pk), actor=self.owner, note="no")
        with self.assertRaises(AccountRuleError):
            execute_transaction(stale, actor=self.owner)
        self.assertEqual(self.balance(), 140.0)

    def test_the_staff_page_a_second_press_says_already_processed(self):
        tx = self.pending()
        self.client.force_login(self.owner)
        url = reverse("staff_transaction_review", args=[tx.pk])
        self.client.post(url, {"decision": "approve", "note": ""})
        r = self.client.post(url, {"decision": "approve", "note": ""}, follow=True)
        self.assertContains(r, "already processed")
        self.assertEqual(self.balance(), 140.0)

    # ---- the payment gateway and staff at the same moment
    def test_the_gateway_never_puts_a_request_back_to_waiting_after_staff_completed_it(self):
        tx = self.pending()
        env = mock.patch.dict("os.environ", {"PAYMENT_WEBHOOK_SECRET": "s3cret"})
        env.start()
        self.addCleanup(env.stop)

        def staff_got_there_first(t, **kwargs):          # staff complete it just as the gateway's message is being handled
            Transaction.objects.filter(pk=t.pk).update(status="completed")
            raise AccountRuleError("This transaction was already processed.")

        body = json.dumps({"payment_id": "p9", "reference": f"DEP-{tx.pk}", "amount": "40.00", "currency": "USD", "status": "paid"})
        sig = hmac.new(b"s3cret", body.encode(), hashlib.sha256).hexdigest()
        with mock.patch("clients.payments.execute_transaction", side_effect=staff_got_there_first):
            r = self.client.post(reverse("gateway_notify"), body, content_type="application/json", HTTP_X_SIGNATURE=sig)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Transaction.objects.get(pk=tx.pk).status, "completed")        # not reset to "pending", which would allow a second credit


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class ClientPageTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.amy.user)

    def post(self, key="k1", amount="25", extra=None):
        data = {"account": self.account.pk, "type": "deposit", "amount": amount, "method": "bank", "reference": "", "note": ""}
        if key is not None:
            data["request_key"] = key
        data.update(extra or {})
        return self.client.post(reverse("client_money"), data, follow=True)

    def test_every_page_has_its_own_key(self):
        keys = [re.search(r'name="request_key" value="([0-9a-f]{32})"', self.client.get(reverse("client_money")).content.decode()).group(1) for _ in range(2)]
        self.assertNotEqual(keys[0], keys[1])

    def test_the_same_page_sent_twice_makes_one_request(self):
        first = self.post("same")
        self.assertContains(first, "received")
        again = self.post("same")
        self.assertContains(again, "already received this request")
        self.assertEqual(Transaction.objects.count(), 1)

    def test_a_new_page_with_a_new_key_is_a_new_request(self):
        self.post("one")
        self.post("two")
        self.assertEqual(Transaction.objects.count(), 2)

    def test_a_page_without_a_key_still_works(self):
        self.assertContains(self.post(None), "received")
        self.assertEqual(Transaction.objects.count(), 1)

    def test_a_mistake_on_the_form_does_not_use_up_the_key(self):
        self.assertNotContains(self.post("fix", amount="0"), "already received")
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertContains(self.post("fix", amount="25"), "received")
        self.assertEqual(Transaction.objects.count(), 1)

    def test_the_key_belongs_to_one_client(self):
        self.post("shared")
        from django.contrib.auth import get_user_model
        from clients.models import Client, TradingAccount
        from mt5.models import MT5Group
        user = get_user_model().objects.create_user("bo@x.io", password="p" * 12, email="bo@x.io", first_name="Bo")
        bo = Client.objects.create(user=user, country="AE", kyc_status="approved")
        acc = TradingAccount.objects.create(client=bo, login=778, group=MT5Group.objects.first(), kind="live", leverage=100, currency="USD", backend="fake")
        _FAKE_ACCOUNTS[778] = {"name": "b", "email": "", "group": "real\\x", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []}
        self.client.force_login(user)
        r = self.client.post(reverse("client_money"), {"account": acc.pk, "type": "deposit", "amount": "5", "method": "bank", "reference": "", "note": "", "request_key": "shared"}, follow=True)
        self.assertContains(r, "received")
        self.assertEqual(Transaction.objects.filter(client=bo).count(), 1)

    @override_settings(CRM_MONEY_REQUESTS_PER_HOUR=3)
    def test_the_fourth_request_in_an_hour_waits(self):
        for n in range(3):
            self.assertContains(self.post(f"k{n}"), "received")
        r = self.post("k3")
        self.assertContains(r, "several requests in the last hour")
        self.assertEqual(Transaction.objects.count(), 3)

    @override_settings(CRM_MONEY_REQUESTS_PER_HOUR=3)
    def test_old_requests_and_other_kinds_do_not_count(self):
        from django.utils import timezone
        for n in range(3):
            request_transaction(self.amy, self.account, "deposit", Decimal("5"), method="bank", actor=self.amy.user)
        Transaction.objects.update(requested_at=timezone.now() - timezone.timedelta(hours=2))
        self.assertContains(self.post("fresh"), "received")


import re  # noqa: E402


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class StaffListPagingTests(Base):
    def test_more_than_fifty_requests_are_paged_and_none_are_lost(self):
        Transaction.objects.bulk_create([Transaction(client=self.amy, account=self.account, type="deposit", amount=Decimal("1"), currency="USD", method="bank", status="pending") for _ in range(120)])
        self.client.force_login(self.owner)
        url = reverse("staff_transactions")
        first = self.client.get(url)
        self.assertEqual(len(first.context["rows"]), 50)
        self.assertContains(first, "120 requests in this tab")
        seen = set()
        for n in (1, 2, 3):
            seen |= {t.pk for t in self.client.get(url, {"status": "pending", "page": n}).context["rows"]}
        self.assertEqual(len(seen), 120)                                       # every request can be reached
        self.assertEqual(self.client.get(url, {"page": 99}).status_code, 200)  # a page number that is too high shows the last page
        self.assertContains(self.client.get(url, {"page": 2}), "page=3")


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class AlertWordingTests(Base):
    def alerts(self):
        from core.notifications import client_page
        return [r["text"] for r in client_page(self.amy, self.amy.user)]

    def test_an_online_payment_that_did_not_open_gets_no_received_alert_but_a_failure_alert(self):
        from unittest import mock
        from clients import rameepay
        from clients.models import RameePayOrder  # noqa: F401
        tx = request_transaction(self.amy, self.account, "deposit", Decimal("100"), method="rameepay", actor=self.amy.user)
        from clients import rameepay_deposit
        with mock.patch("clients.rameepay.generate_order", side_effect=rameepay.RameePayError("IP not allowed")):
            with self.assertRaises(AccountRuleError):
                rameepay_deposit.start_order(tx, return_url="https://x/", actor=self.amy.user)
        texts = self.alerts()
        self.assertFalse([t for t in texts if t.startswith("We received")])
        self.assertTrue([t for t in texts if "could not open the payment page" in t and "100 USD" in t and "Nothing was charged" in t])

    def test_a_bank_deposit_and_a_withdrawal_still_say_received(self):
        request_transaction(self.amy, self.account, "deposit", Decimal("40"), method="bank", actor=self.amy.user)
        request_transaction(self.amy, self.account, "withdrawal", Decimal("10"), method="bank", actor=self.amy.user)
        self.assertEqual(len([t for t in self.alerts() if t.startswith("We received")]), 2)
