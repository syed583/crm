"""Staff find a client by the client ID number and post a deposit or withdrawal from the CRM with one click."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse

from clients.models import Client, Transaction
from clients.tests.test_desk import Base
from mt5.manager_service import _FAKE_ACCOUNTS


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class QuickMoneyTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.detail = reverse("staff_client_detail", args=[self.amy.pk])

    def test_the_client_id_is_shown_on_the_list_the_search_and_the_client_page(self):
        tag = f"ID {self.amy.pk}"
        self.assertContains(self.client.get(reverse("staff_clients")), tag)
        self.assertContains(self.client.get(reverse("staff_search"), {"q": str(self.amy.pk)}), tag)
        self.assertContains(self.client.get(self.detail), f"Client ID {self.amy.pk}")

    def test_the_client_list_finds_a_client_by_id_with_or_without_a_hash(self):
        other = get_user_model().objects.create_user("bo@x.io", password="p" * 12, email="bo@x.io", first_name="Bo")
        bo = Client.objects.create(user=other, country="AE")
        for q in (str(bo.pk), f"#{bo.pk}"):
            page = self.client.get(reverse("staff_clients"), {"q": q})
            self.assertEqual([c.pk for c in page.context["page"]], [bo.pk])          # only that client, not everybody

    def test_the_top_search_box_goes_to_the_client_by_id(self):
        r = self.client.get(reverse("staff_search"), {"q": f"#{self.amy.pk}"})
        self.assertContains(r, reverse("staff_client_detail", args=[self.amy.pk]))

    def test_money_staff_get_deposit_and_withdraw_buttons_everywhere(self):
        for url in (reverse("staff_clients"), reverse("staff_search") + f"?q={self.amy.pk}", self.detail):
            page = self.client.get(url)
            self.assertContains(page, "?pay=deposit#accounts")
            self.assertContains(page, "?pay=withdrawal#accounts")

    def test_staff_without_a_money_role_get_no_buttons_and_cannot_post(self):
        from django.contrib.auth.models import Group
        helper = get_user_model().objects.create_user("helper", password="h" * 12, is_staff=True)
        helper.groups.add(Group.objects.get(name="Sales"))                        # a sales person: sees clients, has no money role
        self.client.force_login(helper)
        for url in (reverse("staff_clients"), reverse("staff_search") + f"?q={self.amy.pk}", self.detail):
            self.assertNotContains(self.client.get(url), "?pay=deposit")
        self.client.post(reverse("staff_post_transaction", args=[self.amy.pk]),
                         {"tx-account": self.account.pk, "tx-type": "deposit", "tx-amount": "5", "tx-method": "bank"})
        self.assertFalse(Transaction.objects.exists())

    def test_a_button_opens_the_form_with_the_type_already_chosen(self):
        for pay in ("deposit", "withdrawal"):
            page = self.client.get(self.detail, {"pay": pay})
            self.assertEqual(page.context["money_form"]["type"].value(), pay)
            self.assertContains(page, 'id="post-money"')
        self.assertIsNone(self.client.get(self.detail, {"pay": "nonsense"}).context["money_form"]["type"].value())      # anything else is ignored

    def test_the_form_from_a_button_posts_the_money_from_the_crm(self):
        r = self.client.post(reverse("staff_post_transaction", args=[self.amy.pk]),
                             {"tx-account": self.account.pk, "tx-type": "withdrawal", "tx-amount": "30", "tx-method": "bank", "tx-reference": "slip 9", "tx-note": ""}, follow=True)
        self.assertEqual(r.status_code, 200)
        tx = Transaction.objects.get()
        self.assertEqual((tx.type, tx.amount, tx.status), ("withdrawal", Decimal("30.00"), "completed"))
        self.assertEqual(_FAKE_ACCOUNTS[777]["balance"], 70.0)
