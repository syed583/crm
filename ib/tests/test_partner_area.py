"""Partners work inside the normal client portal: one login, one menu, a Partner (IB) link. The old partner addresses only forward."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from clients.models import Client
from ib.models import IBProfile
from mt5.models import MT5Group

PASSWORD = "Very-strong-pass-123"


class PartnerInThePortalTests(TestCase):
    def user(self, email):
        u = get_user_model().objects.create_user(email, password=PASSWORD, email=email, first_name="Pat")
        return Client.objects.create(user=u, country="AE")

    def test_the_client_menu_has_the_partner_page_and_it_uses_the_same_layout(self):
        c = self.user("c@x.io")
        self.client.force_login(c.user)
        home = self.client.get(reverse("client_home"))
        self.assertContains(home, reverse("partner_home"))
        self.assertContains(home, "Partner (IB)")
        page = self.client.get(reverse("partner_home"))
        self.assertContains(page, "Apply to become a partner")
        self.assertContains(page, reverse("client_money"))            # the normal client menu is there
        self.assertNotContains(page, "Partner area")
        IBProfile.objects.create(client=c, code="PAT1", status="active")
        self.assertContains(self.client.get(reverse("partner_home")), "/r/PAT1/")

    def test_old_partner_addresses_forward_to_the_normal_ones(self):
        self.assertRedirects(self.client.get(reverse("partner_login")), reverse("login"), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("partner_join") + "?ref=boss1"), reverse("register") + "?ref=BOSS1", fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("partner_home")), reverse("login") + "?next=/partner/", fetch_redirect_response=False)
        self.user("p@x.io")
        self.client.post(reverse("login"), {"username": "p@x.io", "password": PASSWORD})
        self.assertRedirects(self.client.get(reverse("partner_password")), reverse("password_change"), fetch_redirect_response=False)

    def test_signing_up_with_a_partner_code_places_the_client_under_them(self):
        boss = IBProfile.objects.create(client=self.user("b@x.io"), code="BOSS1", status="active")
        data = {"first_name": "Sam", "last_name": "S", "email": "sam@x.io", "dial_code": "+971", "phone": "500000001", "country": "India",
                "date_of_birth": "1990-01-01", "password1": PASSWORD, "password2": PASSWORD, "accept_terms": "on", "referral_code": boss.code}
        self.client.post(reverse("register"), data)
        self.assertEqual(Client.objects.get(user__email="sam@x.io").referred_by, boss)


class PartnerDashboardTests(TestCase):
    def setUp(self):
        from decimal import Decimal
        from clients.models import TradingAccount, Transaction
        from ib.models import IBCommission, IBPlan
        u = get_user_model().objects.create_user("boss", password=PASSWORD, email="b@x.io", first_name="Boss")
        self.boss_client = Client.objects.create(user=u, country="AE", kyc_status="approved")
        self.ib = IBProfile.objects.create(client=self.boss_client, code="BOSS1", status="active", plan=IBPlan.objects.create(name="P", per_lot=Decimal("5")))
        self.sub = IBProfile.objects.create(client=Client.objects.create(user=get_user_model().objects.create_user("s", password=PASSWORD, first_name="S"), country="AE"),
                                            code="SUB1", status="pending", parent=self.ib)
        self.kids = []
        for n, kyc in enumerate(("approved", "pending", "rejected", "not_started")):
            c = Client.objects.create(user=get_user_model().objects.create_user(f"k{n}", password=PASSWORD, first_name="K"), country="AE", kyc_status=kyc, referred_by=self.ib)
            self.kids.append(c)
        acc = TradingAccount.objects.create(client=self.kids[0], login=910001, kind="live", status="active", group=MT5Group.objects.create(name="real"+chr(92)+"x"), leverage=100)
        Transaction.objects.create(client=self.kids[0], account=acc, type="deposit", amount=Decimal("500"), status="completed")
        Transaction.objects.create(client=self.kids[0], account=acc, type="withdrawal", amount=Decimal("120"), status="completed")
        Transaction.objects.create(client=self.kids[0], account=acc, type="deposit", amount=Decimal("999"), status="pending")      # not completed: not counted
        lot = IBCommission.objects.create(ib=self.ib, source_client=self.kids[0], kind="lot", lots=Decimal("2"), amount=Decimal("10"), reference="deal:1", symbol="EURUSD")
        IBCommission.objects.create(ib=self.ib, source_client=self.kids[0], kind="override", lots=Decimal("1"), amount=Decimal("3"), reference="deal:2:D:1", symbol="EURUSD")
        IBCommission.objects.create(ib=self.ib, source_client=self.kids[0], kind="reversal", lots=Decimal("2"), amount=Decimal("-10"), reference="rev:1", symbol="EURUSD", reversal_of=lot)
        self.client.force_login(u)

    def test_numbers_and_funnels_cover_only_this_partner(self):
        d = self.client.get(reverse("partner_home")).context["dash"]
        self.assertEqual((float(d["earned"]), float(d["lots"]), d["clients"], d["sub_partners"], float(d["deposits"]), float(d["withdrawals"])),
                         (3.0, 1.0, 4, 1, 500.0, 120.0))
        self.assertEqual([r["count"] for r in d["onboarding"]], [4, 1, 1, 1])
        self.assertEqual([r["count"] for r in d["stage"]], [1, 1, 0])          # funded, trading (a trade in the last 30 days), dormant
        self.assertEqual([r["count"] for r in d["sub_bars"]], [1, 1, 0, 0])

    def test_the_date_range_narrows_the_numbers_and_the_page_shows_the_new_layout(self):
        page = self.client.get(reverse("partner_home"), {"from": "2999-01-01"})
        self.assertEqual((page.context["dash"]["clients"], float(page.context["dash"]["earned"])), (0, 0.0))
        self.assertContains(page, "Welcome back, Boss")
        self.assertContains(page, "Total sub-partners")
        self.assertContains(self.client.get(reverse("partner_home"), {"from": "garbage"}), "All time")


class IBHowToTests(TestCase):
    """Every IB page says in plain words what it is for, and the guide lists them all."""

    def test_each_staff_page_has_the_help_box_and_the_guide_lists_every_page(self):
        from django.contrib.auth import get_user_model
        from clients.tests import make_owner
        from ib.howto import PAGES
        owner = make_owner(get_user_model().objects.create_user("owner-howto", password="p" * 12, is_staff=True))
        self.client.force_login(owner)
        for name in ("staff_ibs", "staff_ib_tree", "staff_ib_payouts", "ib_network", "ib_plans", "ib_symbol_groups", "ib_spreads"):
            r = self.client.get(reverse(name))
            self.assertContains(r, "How this page works", msg_prefix=name)
        guide = self.client.get(reverse("ib_guide"))
        for _, title, _, _ in PAGES:
            self.assertContains(guide, title)
        self.assertNotContains(self.client.get(reverse("staff_ibs")), "manage.py")          # no command lines for the owner
