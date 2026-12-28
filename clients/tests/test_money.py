"""Deposits, withdrawals, staff posting, balance view and the connection-disabled rule, on the fake backend."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from clients.tests import make_owner
from django.test import TestCase, override_settings
from django.urls import reverse

from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption, MT5Group, ProductTier
from mt5.tests.test_importer import SAMPLE

from clients.models import Client, Transaction, TradingAccount
from clients.services import AccountRuleError, open_account, staff_post_transaction


@override_settings(CRM_MT5_FAKE="1")
class MoneyTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.gold = ProductTier.objects.create(name="Gold")
        self.lev = LeverageOption.objects.create(value=100)
        self.live = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.live.product, self.live.kind, self.live.open_for_new_accounts = self.gold, "live", True
        self.live.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        u = get_user_model().objects.create_user("alice", password="p" * 12, first_name="Alice", last_name="T", email="a@x.io")
        self.client_obj = Client.objects.create(user=u, country="AE", kyc_status=Client.KYC.APPROVED)
        self.account, _ = open_account(self.client_obj, self.live, self.lev, "live", actor=self.staff)
        self.client.login(username="alice", password="p" * 12)

    def test_client_requests_deposit_staff_approves_and_mt5_balance_moves(self):
        r = self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "deposit", "amount": "250.00",
                                                       "method": "bank", "reference": "TRX-1"}, follow=True)
        self.assertContains(r, "Deposit request of 250.00 USD received")
        tx = Transaction.objects.get()
        self.assertEqual(tx.status, Transaction.Status.PENDING)
        # staff approves
        self.client.logout(); self.client.force_login(self.staff)
        r = self.client.get(reverse("staff_transactions"))
        self.assertContains(r, "TRX-1")
        r = self.client.post(reverse("staff_transaction_review", args=[tx.pk]), {"decision": "approve", "note": "seen on bank"}, follow=True)
        self.assertContains(r, "executed on MT5")
        tx.refresh_from_db(); self.account.refresh_from_db()
        self.assertEqual(tx.status, Transaction.Status.COMPLETED)
        self.assertIsNotNone(tx.mt5_deal)
        self.assertEqual(tx.balance_after, 250.0)
        self.assertEqual(self.account.last_balance, 250.0)
        # approving twice is refused
        r = self.client.post(reverse("staff_transaction_review", args=[tx.pk]), {"decision": "approve"}, follow=True)
        self.assertContains(r, "already processed")

    def test_withdrawal_limited_to_balance_and_pending(self):
        staff_post_transaction(self.account, "deposit", Decimal("100"), method="internal", reference="", note="", actor=self.staff)
        r = self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "withdrawal", "amount": "150", "holder": "A Client", "bank": "Test Bank", "number": "AE070331234567890123456",
                                                       "method": "bank"}, follow=True)
        self.assertContains(r, "Only 100.00 USD is available")
        r = self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "withdrawal", "amount": "60", "holder": "A Client", "bank": "Test Bank", "number": "AE070331234567890123456",
                                                       "method": "bank"}, follow=True)
        self.assertContains(r, "Withdrawal request of 60.00 USD received")
        r = self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "withdrawal", "amount": "50", "holder": "A Client", "bank": "Test Bank", "number": "AE070331234567890123456",
                                                       "method": "bank"}, follow=True)
        self.assertContains(r, "Only 40.00 USD is available")
        # staff rejects the first, then the client can withdraw again
        tx = Transaction.objects.get(type="withdrawal", status="pending")
        self.client.logout(); self.client.force_login(self.staff)
        self.client.post(reverse("staff_transaction_review", args=[tx.pk]), {"decision": "reject", "note": "call client"})
        tx.refresh_from_db()
        self.assertEqual((tx.status, tx.staff_note), (Transaction.Status.REJECTED, "call client"))

    def test_withdrawal_needs_kyc(self):
        self.client_obj.kyc_status = Client.KYC.PENDING
        self.client_obj.save()
        r = self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "withdrawal", "amount": "10", "holder": "A Client", "bank": "Test Bank", "number": "AE070331234567890123456",
                                                       "method": "bank"}, follow=True)
        self.assertContains(r, "Withdrawals need approved KYC")

    def test_the_client_page_is_in_numbered_steps_with_a_live_summary_and_the_old_ids_still_there(self):
        page = self.client.get(reverse("client_money"))
        for text in ("Choose the account", "Payment method", ">Amount<", 'id="sum-amt"', 'id="sum-method"', 'id="money-form"', 'id="money-amount"',
                     'name="method"', 'big mny-submit', "Add a reference, a note or a promo code"):
            self.assertContains(page, text)
        self.assertContains(page, 'data-type="withdrawal"')                          # this client has a real account, so Withdraw is there
        self.assertContains(page, 'id="payout-step" hidden')                          # the payout box stays hidden until Withdraw is chosen
        wd = self.client.get(reverse("client_money"), {"type": "withdrawal"})
        self.assertNotContains(wd, 'id="payout-step" hidden')
        self.assertContains(wd, "Where should we send it?")

    def test_the_staff_desk_has_status_tabs_with_counts_and_one_decision_box_per_waiting_request(self):
        for amount in ("10", "20"):
            self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "deposit", "amount": amount, "method": "bank", "reference": "TAB-" + amount})
        done = Transaction.objects.get(reference="TAB-10")
        done.status = Transaction.Status.COMPLETED
        done.save()
        self.client.logout(); self.client.force_login(self.staff)
        page = self.client.get(reverse("staff_transactions"))
        tabs = {v: n for v, _l, n in page.context["status_tabs"]}
        self.assertEqual((tabs["pending"], tabs["completed"], page.context["all_count"]), (1, 1, 2))
        self.assertContains(page, 'href="?status=completed"')
        self.assertContains(page, "TAB-20")
        self.assertNotContains(page, "TAB-10")                                       # the default tab is the waiting ones
        self.assertEqual(page.content.decode().count('name="decision"'), 1)
        everything = self.client.get(reverse("staff_transactions"), {"status": ""})
        self.assertContains(everything, "TAB-10")
        self.assertContains(everything, "TAB-20")

    def test_the_client_ib_switch_shows_only_for_someone_who_has_an_ib_profile(self):
        from ib.models import IBProfile
        page = self.client.get(reverse("client_money")).content.decode()
        self.assertNotIn("portal-switch", page)                       # a client who is not an IB has no switch
        IBProfile.objects.create(client=self.client_obj, code="IBTEST1")
        page = self.client.get(reverse("client_money")).content.decode()
        self.assertIn('class="portal-switch"', page)
        self.assertRegex(page, r'<a href="/client/" class="on"[^>]*>Client</a><a href="/partner/" class="" [^>]*>IB</a>')
        partner = self.client.get(reverse("partner_home")).content.decode()
        self.assertRegex(partner, r'<a href="/client/" class="" [^>]*>Client</a><a href="/partner/" class="on"[^>]*>IB</a>')
        self.client.logout(); self.client.force_login(self.staff)
        self.assertNotIn("portal-switch", self.client.get(reverse("staff_transactions")).content.decode())

    def test_leverage_is_offered_up_to_500_only(self):
        from clients.models import active_leverages
        high = LeverageOption.objects.create(value=1000)
        top = LeverageOption.objects.create(value=500)
        offered = [o.value for o in active_leverages()]
        self.assertIn(500, offered)
        self.assertNotIn(1000, offered)
        with self.assertRaisesMessage(AccountRuleError, "up to 1:500 only"):
            open_account(self.client_obj, self.live, high, "live", actor=self.staff)
        account, _ = open_account(self.client_obj, self.live, top, "live", actor=self.staff)
        self.assertEqual(account.kind, "live")

    def test_an_unverified_client_can_deposit_but_not_withdraw(self):
        self.client_obj.kyc_status = Client.KYC.NOT_STARTED
        self.client_obj.save()
        r = self.client.get(reverse("client_money"))
        self.assertContains(r, "You can deposit now")
        r = self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "deposit", "amount": "100.00", "method": "bank", "reference": "TRX-9"}, follow=True)
        self.assertContains(r, "Deposit request of 100.00 USD received")
        self.assertEqual(Transaction.objects.filter(type="deposit", status="pending").count(), 1)
        r = self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "withdrawal", "amount": "10", "holder": "A Client", "bank": "Test Bank",
                                                       "number": "AE070331234567890123456", "method": "bank"}, follow=True)
        self.assertContains(r, "Withdrawals need approved KYC")
        self.assertFalse(Transaction.objects.filter(type="withdrawal").exists())

    def test_staff_post_bonus_and_credit(self):
        self.client.logout(); self.client.force_login(self.staff)
        r = self.client.post(reverse("staff_post_transaction", args=[self.client_obj.pk]),
                             {"tx-account": self.account.pk, "tx-type": "bonus", "tx-amount": "25", "tx-method": "internal", "tx-reference": "welcome-1"}, follow=True)
        self.assertContains(r, "Bonus of 25.00 USD executed")
        r = self.client.post(reverse("staff_post_transaction", args=[self.client_obj.pk]),
                             {"tx-account": self.account.pk, "tx-type": "credit_in", "tx-amount": "40", "tx-method": "internal", "tx-reference": "CR-1"}, follow=True)
        self.account.refresh_from_db()
        self.assertEqual((self.account.last_balance, self.account.last_credit), (25.0, 40.0))

    def test_balance_view_pages(self):
        staff_post_transaction(self.account, "deposit", Decimal("300"), method="bank", reference="R", note="", actor=self.staff)
        r = self.client.get(reverse("client_account_detail", args=[self.account.pk]))
        self.assertContains(r, "300.00")
        self.assertContains(r, "Read live from MT5 just now")
        self.assertIsNotNone(r.context["o"]["deals"][0].when)
        self.assertEqual(r.context["o"]["summary"]["deposits"], 300.0)
        d = self.client.get(reverse("client_accounts_live")).json()
        self.assertEqual((d["accounts"][0]["login"], d["accounts"][0]["balance"], d["accounts"][0]["floating"]), (self.account.login, 300.0, 0.0))
        self.assertEqual(self.client.get(reverse("client_accounts_live"), {"account": 999999}).json()["accounts"], [])
        r = self.client.get(reverse("client_summary"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.context["totals"]["balance"], r.context["totals"]["deposits"], r.context["totals"]["positions"]), (300.0, 300.0, 0))
        self.client.logout(); self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("staff_account_detail", args=[self.account.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("dashboard")).context["finance"]["deposits"], Decimal("300"))

    def test_other_client_cannot_use_my_account(self):
        other_user = get_user_model().objects.create_user("bob", password="p" * 12)
        Client.objects.create(user=other_user, country="AE", kyc_status=Client.KYC.APPROVED)
        self.client.logout(); self.client.login(username="bob", password="p" * 12)
        r = self.client.post(reverse("client_money"), {"account": self.account.pk, "type": "deposit", "amount": "10", "method": "bank"})
        self.assertEqual(r.status_code, 200)  # form error: not one of the available choices
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertEqual(self.client.get(reverse("client_account_detail", args=[self.account.pk])).status_code, 404)


class ConnectionFlagTests(TestCase):
    def test_group_without_enable_connection_is_not_offered_and_refused(self):
        data = {"verified": True, "total_accounts": 0, "groups": [
            {"name": "real\\A", "currency": "USD", "permissions_flags": 0},
            {"name": "real\\B", "currency": "USD", "permissions_flags": 2},
            {"name": "real\\C", "currency": "USD"},  # unknown flags (old import) stays allowed
        ]}
        import_groups(data, "json")
        lev = LeverageOption.objects.create(value=100)
        GroupMapping.objects.update(kind="live", open_for_new_accounts=True)
        from clients.models import openable_mappings
        self.assertEqual(sorted(m.group.name for m in openable_mappings("live")), ["real\\B", "real\\C"])
        u = get_user_model().objects.create_user("x", password="p" * 12)
        c = Client.objects.create(user=u, country="AE", kyc_status=Client.KYC.APPROVED)
        with self.assertRaises(AccountRuleError) as ctx:
            open_account(c, GroupMapping.objects.get(group__name="real\\A"), lev, "live")
        self.assertIn("Enable connection", str(ctx.exception))
        self.assertIs(MT5Group.objects.get(name="real\\A").connection_enabled, False)
        self.assertIs(MT5Group.objects.get(name="real\\C").connection_enabled, None)


@override_settings(CRM_MT5_FAKE="1")
class FirstDepositTests(TestCase):
    """A client with no real account still sees the deposit form; the deposit opens the account."""

    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.live = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.live.product, self.live.kind, self.live.open_for_new_accounts = ProductTier.objects.create(name="Gold"), "live", True
        self.live.save()
        u = get_user_model().objects.create_user("newbie", password="p" * 12, first_name="N", last_name="B", email="n@x.io")
        self.c = Client.objects.create(user=u, country="AE", kyc_status=Client.KYC.PENDING)
        self.client.login(username="newbie", password="p" * 12)

    def test_the_deposit_form_is_there_without_a_real_account(self):
        r = self.client.get(reverse("client_money"))
        self.assertContains(r, 'id="money-form"')
        self.assertContains(r, "Confirm deposit")
        self.assertNotContains(r, "Deposits and withdrawals work on real accounts")
        self.assertNotContains(r, 'data-type="withdrawal">&#8593;')

    def test_the_deposit_opens_the_real_account_and_requests_the_money(self):
        r = self.client.post(reverse("client_money"), {"type": "deposit", "amount": "300.00", "method": "bank", "reference": "T1",
                                                       "mapping": self.live.pk, "leverage": self.lev.pk}, follow=True)
        acct = TradingAccount.objects.get(client=self.c, kind="live")
        tx = Transaction.objects.get()
        self.assertEqual((tx.account_id, tx.type, tx.amount, tx.status), (acct.pk, "deposit", Decimal("300.00"), Transaction.Status.PENDING))
        self.assertContains(r, "was opened for this deposit")

    def test_a_bad_amount_opens_no_account(self):
        self.client.post(reverse("client_money"), {"type": "deposit", "amount": "0", "method": "bank", "mapping": self.live.pk, "leverage": self.lev.pk})
        self.assertFalse(TradingAccount.objects.filter(client=self.c).exists())
        self.assertFalse(Transaction.objects.exists())

    def test_a_withdrawal_without_an_account_is_not_possible(self):
        self.client.post(reverse("client_money"), {"type": "withdrawal", "amount": "50", "method": "bank", "holder": "A", "bank": "B", "number": "1",
                                                   "mapping": self.live.pk, "leverage": self.lev.pk})
        tx = Transaction.objects.filter(type="withdrawal")
        self.assertFalse(tx.exists())

