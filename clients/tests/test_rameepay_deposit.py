"""RameePay deposits at the Owner's fixed dollar to rupee rate. No network, no email, no payment: the sender is replaced in every test."""

import json
import os
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients import rameepay as rp
from clients.models import AuditLog, Client, RameePayOrder, Transaction
from clients.services import open_account
from clients.tests import make_owner
from core import rates
from core.models import Setting, SettingChange
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

KEY = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"       # made-up test keys
ENV = {"RAMEEPAY_AGENT_CODE": "TESTAGENT1234", "RAMEEPAY_ENCRYPTION_KEY": KEY, "RAMEEPAY_SIGNING_KEY": "ff" * 32}


class RateMathTests(SimpleTestCase):
    def test_fifty_dollars_at_one_hundred_is_five_thousand_rupees_and_odd_amounts_round_to_the_paisa(self):
        self.assertEqual(rates.inr_for(50, Decimal("100")), Decimal("5000.00"))
        self.assertEqual(rates.inr_for("33.33", Decimal("83.4567")), Decimal("2781.61"))
        self.assertEqual(rates.parse_rate("83.5"), Decimal("83.5000"))
        for bad in ("0", "-5", "abc", "", "nan", "inf", "5000", "0.5"):
            with self.subTest(bad), self.assertRaises(ValueError):
                rates.parse_rate(bad)


@override_settings(CRM_MT5_FAKE="1")
class RateSettingTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("owner", password="s" * 12, is_staff=True, first_name="Olive", last_name="Owner"))
        self.finance = get_user_model().objects.create_user("fin", password="s" * 12, is_staff=True)
        from django.contrib.auth.models import Group
        self.finance.groups.add(Group.objects.get_or_create(name="Finance")[0])

    def test_the_default_is_one_hundred_and_only_the_owner_can_open_or_change_it(self):
        self.assertEqual(rates.usd_inr_rate(), Decimal("100"))
        for user in (self.finance, get_user_model().objects.create_user("c", password="p" * 12)):
            self.client.force_login(user)
            self.assertNotEqual(self.client.get(reverse("usd_inr_rate")).status_code, 200)
            self.client.post(reverse("usd_inr_rate"), {"rate": "90"})
        self.assertEqual(rates.usd_inr_rate(), Decimal("100"))
        self.assertFalse(SettingChange.objects.exists())

    def test_a_change_is_saved_with_who_when_from_what_and_why_and_bad_values_are_refused(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("usd_inr_rate"))
        self.assertContains(page, "5000.00 INR")
        self.assertContains(page, "has not been changed yet")
        r = self.client.post(reverse("usd_inr_rate"), {"rate": "84.25", "note": "Bank rate moved"}, follow=True)
        self.assertContains(r, "New RameePay deposits use 84.2500")
        self.assertEqual(rates.usd_inr_rate(), Decimal("84.25"))
        change = SettingChange.objects.get()
        self.assertEqual((change.old_value, change.new_value, change.note, change.changed_by), ("100.0000", "84.2500", "Bank rate moved", self.owner))
        self.assertIsNotNone(change.changed_at)
        self.assertContains(r, "Olive Owner")
        self.assertContains(r, "Bank rate moved")
        self.assertTrue(AuditLog.objects.filter(action="settings_changed", detail__contains="100.0000 -> 84.2500").exists())
        for bad in ("0", "abc", "-3", "99999"):
            self.assertContains(self.client.post(reverse("usd_inr_rate"), {"rate": bad}, follow=True), "rate")
        self.client.post(reverse("usd_inr_rate"), {"rate": "84.25"})                            # the same rate again is not a change
        self.assertEqual(SettingChange.objects.count(), 1)
        self.assertEqual(rates.usd_inr_rate(), Decimal("84.25"))

    def test_a_broken_stored_value_falls_back_to_the_default(self):
        Setting.set("usd_inr_rate", "garbage")
        self.assertEqual(rates.usd_inr_rate(), Decimal("100"))


@override_settings(CRM_MT5_FAKE="1")
class DepositTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.c = Client.objects.create(user=get_user_model().objects.create_user("dia", password="p" * 12, first_name="Dia", email="dia@x.io"), country="IN", kyc_status="approved")
        self.acc, _ = open_account(self.c, self.m, self.lev, "live", actor=self.staff)
        self.client.force_login(self.c.user)
        self.sent = []
        Setting.set("gateway_rameepay_on", "1")          # the Owner has switched RameePay on

    def fake_post(self, url="https://pay.example/page/1", fail=None):
        def post(endpoint, body, headers=None):
            self.sent.append((endpoint, body))
            if fail:
                raise fail
            amount = rp.decode(KEY, body["payload"])
            return {"success": True, "payload": rp.encode(KEY, {"success": True, "statusCode": 1000, "url": url, "orderid": "R123", "merchantid": amount["orderid"]})}
        return post

    def deposit(self, amount="50", method="rameepay", **extra):
        return self.client.post(reverse("client_money"), {"account": self.acc.pk, "type": "deposit", "amount": amount, "method": method, **extra})

    def test_fifty_dollars_becomes_an_order_of_five_thousand_rupees_and_the_client_is_sent_to_pay(self):
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.rameepay._post_json", self.fake_post()):
            r = self.deposit("50")
        self.assertRedirects(r, "https://pay.example/page/1", fetch_redirect_response=False)
        order = RameePayOrder.objects.get()
        self.assertEqual((order.usd_amount, order.rate, order.inr_amount), (Decimal("50.00"), Decimal("100.0000"), Decimal("5000.00")))
        endpoint, body = self.sent[0]
        self.assertEqual(endpoint, "https://apis.rameepay.io/v2/order/generate")
        sent = rp.decode(KEY, body["payload"])
        self.assertEqual((sent["amount"], sent["orderid"], sent["note"]), (5000.0, order.orderid, f"Deposit {order.transaction_id}"))
        self.assertTrue(sent["rurl"].endswith(reverse("client_money")))
        tx = order.transaction
        self.assertEqual((tx.amount, tx.status, tx.method, tx.reference, tx.currency), (Decimal("50.00"), "pending", "rameepay", order.orderid, "USD"))
        self.assertIn("5000.00 INR at 100.0000", tx.staff_note)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.acc.transactions.filter(status="completed").count(), 0)          # nothing is credited by this step
        self.assertTrue(AuditLog.objects.filter(action="rameepay_order_created", client=self.c).exists())

    def test_a_new_rate_is_used_for_new_deposits_and_an_old_order_keeps_its_own_rate(self):
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.rameepay._post_json", self.fake_post()):
            self.deposit("50")
            Setting.set("usd_inr_rate", "90")
            self.deposit("50")
        first, second = RameePayOrder.objects.order_by("pk")
        self.assertEqual((first.rate, first.inr_amount, second.rate, second.inr_amount), (Decimal("100.0000"), Decimal("5000.00"), Decimal("90.0000"), Decimal("4500.00")))

    def test_if_rameepay_refuses_the_deposit_is_closed_and_nothing_is_left_waiting(self):
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.rameepay._post_json", self.fake_post(fail=rp.RameePayError("down"))):
            r = self.deposit("50")
            followed = self.client.get(r["Location"])
        self.assertContains(followed, "We could not open the RameePay payment page")
        self.assertFalse(RameePayOrder.objects.exists())
        self.assertEqual(Transaction.objects.get().status, "rejected")
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.rameepay._post_json", self.fake_post(url="http://insecure.example/x")):
            self.deposit("20")                                                                 # a payment page that is not https is not used
        self.assertFalse(RameePayOrder.objects.exists())

    def test_when_rameepay_is_not_set_up_it_is_hidden_and_a_forced_request_is_closed(self):
        with mock.patch.dict(os.environ, {"RAMEEPAY_AGENT_CODE": "", "RAMEEPAY_ENCRYPTION_KEY": "", "RAMEEPAY_SIGNING_KEY": ""}):
            self.assertNotContains(self.client.get(reverse("client_money")), 'value="rameepay"')
            r = self.deposit("50")
            self.assertContains(r, "This payment method is not available")
        self.assertEqual((RameePayOrder.objects.count(), Transaction.objects.count()), (0, 0))
        with mock.patch.dict(os.environ, ENV):
            page = self.client.get(reverse("client_money"))
            self.assertContains(page, 'value="rameepay"')
            self.assertContains(page, "data-rates=")
            self.assertContains(page, "100.0")

    def test_a_deposit_starts_on_the_gateway_that_is_on_and_on_bank_when_none_is(self):
        with mock.patch.dict(os.environ, ENV):
            page = self.client.get(reverse("client_money"))
        self.assertContains(page, 'data-default="rameepay"')
        self.assertRegex(page.content.decode(), r'<input type="radio" name="method" value="rameepay" checked>')
        self.assertNotRegex(page.content.decode(), r'<input type="radio" name="method" value="bank" checked>')
        Setting.set("gateway_rameepay_on", "0")
        with mock.patch.dict(os.environ, ENV):
            page = self.client.get(reverse("client_money"))
        self.assertContains(page, 'data-default="bank"')
        self.assertRegex(page.content.decode(), r'<input type="radio" name="method" value="bank" checked>')

    def test_switched_off_it_is_hidden_and_refused_even_when_it_is_set_up(self):
        Setting.set("gateway_rameepay_on", "0")
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.rameepay._post_json", self.fake_post()):
            self.assertNotContains(self.client.get(reverse("client_money")), 'value="rameepay"')
            r = self.deposit("50")
        self.assertContains(r, "This payment method is not available")
        self.assertEqual((self.sent, Transaction.objects.count()), ([], 0))

    def test_rameepay_is_for_deposits_only_and_staff_cannot_pick_it(self):
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.rameepay._post_json", self.fake_post()):
            r = self.client.post(reverse("client_money"), {"account": self.acc.pk, "type": "withdrawal", "amount": "10", "method": "rameepay"})
        self.assertContains(r, "for deposits only")
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(self.sent, [])
        self.client.force_login(self.staff)
        staff_form = self.client.get(reverse("staff_client_detail", args=[self.c.pk]))
        self.assertNotContains(staff_form, 'value="rameepay"')
