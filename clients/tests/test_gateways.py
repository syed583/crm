"""The Owner's gateway switches, the rates for each currency, and X-Link deposits (no network: the sender is replaced)."""

import os
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients import xlink
from clients.models import AuditLog, Client, Transaction, XLinkOrder
from clients.services import open_account
from clients.tests import make_owner
from core import gateways, rates
from core.models import Setting, SettingChange
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

ENV = {"XLINK_BASE_URL": "https://api.stage.example.test/api/v1", "XLINK_SHOP_ID_VND": "123", "XLINK_SHOP_ID_IDR": "124", "XLINK_SHOP_ID_MYR": "125",
       "XLINK_API_KEY_VND": "k-vnd", "XLINK_API_KEY_IDR": "k-idr", "XLINK_API_KEY_MYR": "k-myr",
       "XLINK_METHOD_ID_VND": "m-vnd", "XLINK_METHOD_ID_IDR": "m-idr", "XLINK_METHOD_ID_MYR": "m-myr", "RAMEEPAY_AGENT_CODE": "", "RAMEEPAY_ENCRYPTION_KEY": "", "RAMEEPAY_SIGNING_KEY": ""}


class RateMathTests(SimpleTestCase):
    def test_each_currency_has_its_own_limits_and_whole_units_for_dong_and_rupiah(self):
        self.assertEqual(rates.parse_currency_rate("25400", "VND"), Decimal("25400.0000"))
        self.assertEqual(rates.parse_currency_rate("4.45", "MYR"), Decimal("4.4500"))
        for cur, bad in (("VND", "25"), ("VND", "abc"), ("MYR", "400"), ("IDR", "0"), ("MYR", "nan")):
            with self.subTest(f"{cur} {bad}"), self.assertRaises(ValueError):
                rates.parse_currency_rate(bad, cur)
        self.assertEqual(rates.local_amount(50, "VND", Decimal("25400")), Decimal("1270000"))
        self.assertEqual(rates.local_amount("33.33", "MYR", Decimal("4.45")), Decimal("148.32"))
        self.assertEqual(rates.local_amount(10, "IDR", Decimal("16000.5")), Decimal("160005"))


@override_settings(CRM_MT5_FAKE="1")
class GatewayTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.owner = make_owner(get_user_model().objects.create_user("owner", password="s" * 12, is_staff=True, first_name="Olive"))
        self.c = Client.objects.create(user=get_user_model().objects.create_user("vi", password="p" * 12, first_name="Vi", email="vi@x.io"), country="VN", kyc_status="approved")
        self.acc, _ = open_account(self.c, self.m, self.lev, "live", actor=self.owner)
        self.sent = []

    def fake(self, url="https://pay.example/xl/1", fail=None, answer=None):
        def post(endpoint, key, body):
            self.sent.append((endpoint, key, body))
            if fail:
                raise fail
            return answer if answer is not None else {"id": "op-1", "payment_url": url}
        return post

    def deposit(self, method, amount="50", **extra):
        self.client.force_login(self.c.user)
        return self.client.post(reverse("client_money"), {"account": self.acc.pk, "type": "deposit", "amount": amount, "method": method, **extra})

    # ---- the admin page
    def test_only_the_owner_sees_the_page_and_a_gateway_cannot_go_on_until_it_is_ready(self):
        self.client.force_login(get_user_model().objects.create_user("fin", password="s" * 12, is_staff=True))
        self.assertNotEqual(self.client.get(reverse("gateways")).status_code, 200)
        self.client.force_login(self.owner)
        with mock.patch.dict(os.environ, ENV):
            page = self.client.get(reverse("gateways"))
            for text in ("Payment gateways", "RameePay", "X-Link", "Vietnam (VND)", "Indonesia (IDR)", "Malaysia (MYR)", "Set the USD to VND rate first"):
                self.assertContains(page, text)
            r = self.client.post(reverse("gateways"), {"gateway": "xlink_vnd", "action": "on"}, follow=True)
            self.assertContains(r, "cannot be switched on yet")
            self.assertFalse(gateways.is_on("xlink_vnd"))
            self.client.post(reverse("gateways"), {"gateway": "xlink_vnd", "action": "rate", "rate": "25400", "note": "bank rate"})
            self.assertEqual(rates.rate_for("VND"), Decimal("25400.0000"))
            ch = SettingChange.objects.get(key="usd_vnd_rate")
            self.assertEqual((ch.old_value, ch.new_value, ch.note, ch.changed_by), ("", "25400.0000", "bank rate", self.owner))
            self.client.post(reverse("gateways"), {"gateway": "xlink_vnd", "action": "rate", "rate": "10"})              # out of range: refused
            self.assertEqual(rates.rate_for("VND"), Decimal("25400.0000"))
            r = self.client.post(reverse("gateways"), {"gateway": "xlink_vnd", "action": "on"}, follow=True)
            self.assertContains(r, "is now ON")
            self.assertTrue(gateways.available(gateways.BY_KEY["xlink_vnd"]))
            self.assertTrue(AuditLog.objects.filter(action="gateway_switched", detail__contains="Vietnam on").exists())
        with mock.patch.dict(os.environ, {**ENV, "XLINK_API_KEY_VND": ""}):
            self.assertFalse(gateways.available(gateways.BY_KEY["xlink_vnd"]))      # with a key gone it is not ready any more, even though it is on

    # ---- what clients see
    def test_a_gateway_shows_to_clients_only_while_it_is_on_and_ready(self):
        Setting.set("usd_myr_rate", "4.45")
        with mock.patch.dict(os.environ, ENV):
            self.client.force_login(self.c.user)
            self.assertNotContains(self.client.get(reverse("client_money")), 'value="xlink_myr"')           # ready but not switched on
            gateways.set_on("xlink_myr", True)
            page = self.client.get(reverse("client_money"))
            self.assertContains(page, 'value="xlink_myr"')
            self.assertNotContains(page, 'value="xlink_vnd"')
            gateways.set_on("xlink_myr", False)                                                              # switched off again: gone at once
            self.assertNotContains(self.client.get(reverse("client_money")), 'value="xlink_myr"')

    # ---- an X-Link deposit
    def test_malaysia_needs_no_details_and_fifty_dollars_becomes_ringgit_at_the_fixed_rate(self):
        Setting.set("usd_myr_rate", "4.45")
        gateways.set_on("xlink_myr", True)
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.xlink._post_json", self.fake()):
            r = self.deposit("xlink_myr", "50")
        self.assertRedirects(r, "https://pay.example/xl/1", fetch_redirect_response=False)
        order = XLinkOrder.objects.get()
        self.assertEqual((order.currency, order.usd_amount, order.rate, order.local_amount, order.status), ("MYR", Decimal("50.00"), Decimal("4.4500"), Decimal("222.50"), "PENDING"))
        endpoint, key, body = self.sent[0]
        self.assertEqual(endpoint, "https://api.stage.example.test/api/v1/public/payment-links")
        self.assertEqual(key, "k-myr")
        self.assertEqual((body["shop_id"], body["payment_method_type_id"], body["operation_type"], body["amount"], body["currency"], body["operation_number"]),
                         (125, "m-myr", "PAYIN", "222.50", "MYR", order.operation_number))
        self.assertNotIn("metadata", body)
        self.assertEqual(Transaction.objects.get().status, "pending")
        self.assertEqual((len(mail.outbox), self.acc.transactions.filter(status="completed").count()), (0, 0))      # nothing is credited or emailed

    def test_vietnam_and_indonesia_need_the_payers_bank_details_and_they_are_sent_as_x_link_asks(self):
        Setting.set("usd_vnd_rate", "25400")
        Setting.set("usd_idr_rate", "16000")
        gateways.set_on("xlink_vnd", True)
        gateways.set_on("xlink_idr", True)
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.xlink._post_json", self.fake()):
            self.assertContains(self.deposit("xlink_vnd", "50"), "Needed to open the payment page")                 # nothing typed
            self.assertFalse(Transaction.objects.exists())
            self.deposit("xlink_vnd", "50", pay_bank_code="ACB", pay_account_number="123456", pay_account_name="Vi Nguyen")
            self.deposit("xlink_idr", "10", pay_bank_code="070010", pay_account_name="Vi", pay_email="vi@x.io", pay_phone="62812345")
        vnd, idr = [b for _, _, b in self.sent]
        self.assertEqual((vnd["amount"], vnd["metadata"], vnd["shop_id"]), ("1270000", {"bank_code": "ACB", "account_number": "123456", "account_name": "Vi Nguyen"}, 123))
        self.assertEqual((idr["amount"], idr["metadata"], idr["shop_id"]), ("160000", {"bank_code": "070010", "customer_email": "vi@x.io", "account_name": "Vi", "customer_phone": "62812345"}, 124))

    def test_a_refused_link_closes_the_deposit_and_withdrawals_cannot_use_a_gateway(self):
        Setting.set("usd_myr_rate", "4.45")
        gateways.set_on("xlink_myr", True)
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.xlink._post_json", self.fake(fail=xlink.XLinkError("down"))):
            r = self.deposit("xlink_myr", "50")
            self.assertContains(self.client.get(r["Location"]), "We could not open the payment page")
            self.assertEqual((XLinkOrder.objects.count(), Transaction.objects.get().status), (0, "rejected"))
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.xlink._post_json", self.fake(answer={"id": "x"})):    # an answer without a payment page
            self.deposit("xlink_myr", "20")
        self.assertEqual(XLinkOrder.objects.count(), 0)
        with mock.patch.dict(os.environ, ENV), mock.patch("clients.xlink._post_json", self.fake()):
            w = self.client.post(reverse("client_money"), {"account": self.acc.pk, "type": "withdrawal", "amount": "10", "method": "xlink_myr"})
        self.assertContains(w, "deposits only")

    def test_the_link_is_found_in_the_usual_places_and_secrets_never_appear_in_errors(self):
        with mock.patch.dict(os.environ, ENV):
            nested = xlink.create_payment_link("MYR", amount="1.00", operation_number="DEP1Xab", payer_id="c1", post=lambda u, k, b: {"data": {"link": "https://pay.example/n", "operation_id": "o9"}})
            self.assertEqual((nested["url"], nested["id"]), ("https://pay.example/n", "o9"))
            for bad in ({}, {"url": "http://insecure.example"}, {"data": {"x": 1}}):
                with self.assertRaises(xlink.XLinkError) as e:
                    xlink.create_payment_link("MYR", amount="1.00", operation_number="DEP1Xab", payer_id="c1", post=lambda u, k, b, bad=bad: bad)
                self.assertNotIn("k-myr", str(e.exception))
        with mock.patch.dict(os.environ, {**ENV, "XLINK_API_KEY_MYR": ""}):
            with self.assertRaises(xlink.XLinkError) as e:
                xlink.create_payment_link("MYR", amount="1.00", operation_number="DEP1Xab", payer_id="c1")
            self.assertIn(".env", str(e.exception))
