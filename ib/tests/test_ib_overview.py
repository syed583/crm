"""The IB page in numbers: clients brought, what they deposited and withdrew, the IB's rate, and what the IB earned."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction
from clients.tests import make_owner
from ib.models import IBCommission, IBPlan, IBProfile
from ib.overview import overview
from mt5.models import MT5Group


@override_settings(CRM_MT5_FAKE="1")
class IBOverviewTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.client.force_login(make_owner(U.objects.create_user("boss", password="s" * 12, is_staff=True)))
        self.plan = IBPlan.objects.create(name="Gold plan", per_lot=Decimal("4"), deposit_percent=Decimal("2"), cpa_amount=Decimal("50"),
                                          cpa_min_deposit=Decimal("500"), min_payout=Decimal("20"), auto_payout=True)
        self.ib = IBProfile.objects.create(client=Client.objects.create(user=U.objects.create_user("ibman", password="p" * 12, first_name="Ibra", last_name="Him"), country="India"),
                                           code=IBProfile.new_code(), status="active", plan=self.plan)
        self.group = MT5Group.objects.create(name="real\\x\\A")
        self.ann = self.make("ann", "Ann", "Lee")
        self.bob = self.make("bob", "Bob", "Ray")
        self.stranger = Client.objects.create(user=U.objects.create_user("zed", password="p" * 12, first_name="Zed", last_name="Not"), country="India")   # not under this IB
        self.acc = {c.pk: TradingAccount.objects.create(client=c, login=920000 + c.pk, kind="live", status="active", group=self.group, leverage=100)
                    for c in (self.ann, self.bob, self.stranger)}

    def make(self, username, first, last):
        u = get_user_model().objects.create_user(username, password="p" * 12, first_name=first, last_name=last)
        return Client.objects.create(user=u, country="India", referred_by=self.ib, kyc_status="approved")

    def tx(self, client, kind, amount, status="completed", account=None):
        return Transaction.objects.create(client=client, account=account or self.acc[client.pk], type=kind, amount=Decimal(amount), status=status, method="bank")

    def commission(self, client, kind, amount, lots="0", ref="", status="pending", earned=None, level=1):
        return IBCommission.objects.create(ib=self.ib, source_client=client, kind=kind, amount=Decimal(amount), lots=Decimal(lots), level=level, status=status,
                                           reference=ref, earned_at=earned or timezone.now())

    def test_counts_and_totals_cover_only_this_ibs_clients_completed_live_money(self):
        self.tx(self.ann, "deposit", "1000")
        self.tx(self.ann, "deposit", "500")
        self.tx(self.ann, "withdrawal", "300")
        self.tx(self.bob, "deposit", "200")
        self.tx(self.bob, "withdrawal", "999", status="pending")                       # waiting: shown apart, not counted
        self.tx(self.bob, "deposit", "5000", status="rejected")
        demo = TradingAccount.objects.create(client=self.bob, login=999001, kind="demo", status="active", group=self.group, leverage=100)
        self.tx(self.bob, "deposit", "7777", account=demo)                              # demo money never counts
        self.tx(self.stranger, "deposit", "4242")                                       # someone else's client
        o = overview(self.ib)
        self.assertEqual((o["clients"], o["funded"], o["approved"]), (2, 2, 2))
        self.assertEqual((o["deposits"], o["withdrawals"], o["net"], o["waiting_wd"]), (Decimal("1700"), Decimal("300"), Decimal("1400"), Decimal("999")))
        rows = {r["client"].pk: r for r in o["rows"]}
        self.assertEqual((rows[self.ann.pk]["deposits"], rows[self.ann.pk]["withdrawals"], rows[self.ann.pk]["net"]), (Decimal("1500"), Decimal("300"), Decimal("1200")))
        self.assertEqual(rows[self.bob.pk]["waiting_wd"], Decimal("999"))
        self.assertEqual(o["rows"][0]["client"], self.ann)                              # biggest depositor first

    def test_earnings_by_kind_and_per_client_and_paid_against_waiting(self):
        self.commission(self.ann, "lot", "40", lots="10", ref="deal:1")
        self.commission(self.ann, "deposit", "30", ref="tx:1", status="paid")
        self.commission(self.bob, "cpa", "50", ref="tx:2")
        self.commission(self.bob, "override", "9", ref="deal:9", level=2)               # from a sub-IB, not Bob's own
        o = overview(self.ib)
        self.assertEqual((o["earned"], o["paid"], o["pending"], o["lots"]), (Decimal("129"), Decimal("30"), Decimal("99"), Decimal("10")))
        kinds = {k["label"]: k for k in o["by_kind"]}
        self.assertEqual(kinds["Per lot"]["total"], Decimal("40"))
        self.assertEqual(kinds["Per lot"]["lots"], Decimal("10"))
        self.assertEqual(kinds["Sub-IB difference"]["total"], Decimal("9"))
        self.assertEqual({r["client"].pk: r["earned"] for r in o["rows"]}, {self.ann.pk: Decimal("70"), self.bob.pk: Decimal("50")})
        self.assertEqual(o["earned_from_clients"], Decimal("120"))

    def test_the_date_filter_limits_money_and_earnings_but_not_the_client_count(self):
        old = timezone.now() - timedelta(days=40)
        self.tx(self.ann, "deposit", "100")
        t = self.tx(self.ann, "deposit", "900")
        Transaction.objects.filter(pk=t.pk).update(requested_at=old)
        self.commission(self.ann, "lot", "5", ref="deal:5")
        self.commission(self.ann, "lot", "50", ref="deal:6", earned=old)
        since = (timezone.now() - timedelta(days=10)).date().isoformat()
        o = overview(self.ib, date_from=since)
        self.assertEqual((o["deposits"], o["earned"], o["clients"], o["filtered"]), (Decimal("100"), Decimal("5"), 2, True))
        self.assertEqual(overview(self.ib, date_from="not a date")["deposits"], Decimal("1000"))

    def test_the_rate_is_explained_in_plain_sentences(self):
        text = " ".join(overview(self.ib)["rate_lines"])
        for part in ("Gold plan", "4.00 USD", "2.00% of each completed deposit", "50.00 USD for each client", "500.00 USD", "automatically once 20.00 USD"):
            self.assertIn(part, text)
        bare = IBProfile.objects.create(client=Client.objects.create(user=get_user_model().objects.create_user("n", password="p" * 12), country="India"), code=IBProfile.new_code())
        self.assertIn("No rebate rule yet", overview(bare)["rate_lines"][0])

    def test_the_page_shows_all_of_it_and_the_page_is_for_money_roles_only(self):
        self.tx(self.ann, "deposit", "1500")
        self.tx(self.ann, "withdrawal", "300")
        self.commission(self.ann, "lot", "40", lots="10", ref="deal:1")
        page = self.client.get(reverse("staff_ib_detail", args=[self.ib.pk]))
        for text in ('id="ib-overview"', "Clients brought", "Their deposits", "Their withdrawals", "Net deposits", "IB rate: how this IB earns", "Gold plan",
                     "What the IB earned, by kind", "Per lot", 'id="ib-clients"', "Ann Lee", "1500.00", "300.00", "1200.00", "40.00"):
            self.assertContains(page, text)
        self.assertNotContains(page, "Zed Not")
        self.assertContains(self.client.get(reverse("staff_ib_detail", args=[self.ib.pk]), {"from": "2020-01-01", "to": "2030-01-01"}), "Money and earnings in the dates chosen")
        support = get_user_model().objects.create_user("help", password="p" * 12, is_staff=True)
        self.client.force_login(support)
        self.assertIn(self.client.get(reverse("staff_ib_detail", args=[self.ib.pk])).status_code, (302, 403))
