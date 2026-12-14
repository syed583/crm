"""The partner settlement page: linked accounts, the result from MT5 or typed, saved runs that never change, and the exports."""

import csv
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal as D
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from clients.models import Client, PartnerAccount, PartnerSettlement, SavedRunError, ServerOperation
from clients.tests.test_desk import Base
from clients.tests.test_settlement import person
from ib.models import IBProfile
from mt5.manager_service import DealInfo, _FAKE_ACCOUNTS


def yesterday():
    return datetime.now(dt_timezone.utc).date() - timedelta(days=1)


def deal(n, when, action, profit, swap=0.0, commission=0.0):
    return DealInfo(ticket=n, time=when, action=action, entry=1 if action < 2 else 0, symbol="EURUSD" if action < 2 else "", volume_lots=1.0,
                    price=1.1, profit=profit, swap=swap, commission=commission, comment="")


@override_settings(CRM_MT5_FAKE="1")
class PartnerSettlementTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        noon = int(datetime.combine(yesterday(), datetime.min.time(), tzinfo=dt_timezone.utc).timestamp()) + 43200
        # 777 lost 105 yesterday (swap and commission included) and deposited 50; 555 won 40; a trade of today is not part of yesterday
        _FAKE_ACCOUNTS[777]["deals"] = [deal(1, noon, 0, -100.0, -2.0, -3.0), deal(2, noon, 2, 50.0), deal(3, int(time.time()), 0, 7.0)]
        _FAKE_ACCOUNTS[555]["deals"] = [deal(4, noon, 1, 40.0)]
        self.partner = self.make_partner("TEST0001")
        self.other = self.make_partner("TEST0002")
        self.client.force_login(person("desk.user", "Settlement desk"))
        self.url = reverse("partner_settlement")

    def make_partner(self, code):
        user = get_user_model().objects.create_user(f"{code.lower()}@example.test", password="p" * 12, first_name="Hidden", last_name=f"Name{code[-1]}")
        return IBProfile.objects.create(client=Client.objects.create(user=user, country="AE"), code=code, status="active")

    def post(self, do, **data):
        return self.client.post(self.url, {"do": do, "partner": "TEST0001", **data}, follow=True)

    def boxes(self, **more):
        day = yesterday().isoformat()
        return {"partner": "TEST0001", "from": day, "to": day, "c": "50", "a": "10", "b": "40", "source": "manual", "t": "-20000", **more}

    def save(self, **more):
        data = self.boxes(**more)
        data.pop("partner")
        return self.post("save", **data)

    def calculate(self, **more):
        return self.client.get(self.url, {"calc": "1", **self.boxes(**more)})

    # ------------------------------------------------------------ accounts
    def test_accounts_are_entered_once_and_used_again(self):
        self.post("link", accounts="777, 555")
        self.assertEqual(list(PartnerAccount.objects.filter(partner=self.partner).values_list("login", flat=True)), [555, 777])
        self.post("link", accounts="777")                                    # again: nothing doubles
        self.assertEqual(PartnerAccount.objects.count(), 2)
        page = self.client.get(self.url, {"partner": "test0001"})            # a later visit: still there, and MT5 is the source
        self.assertEqual((page.context["accounts"], page.context["boxes"]["source"]), ([555, 777], "mt5"))
        for _ in range(2):
            result = self.calculate(source="mt5", t="").context["result"]
            self.assertEqual(result["run"].t_usd, D("-65.00"))
            self.assertEqual([(a["login"], a["pl"]) for a in result["run"].accounts], [(555, 40.0), (777, -105.0)])
        self.post("unlink", login="555")
        self.assertEqual(self.calculate(source="mt5").context["result"]["run"].t_usd, D("-105.00"))

    def test_an_account_belongs_to_one_partner_and_must_be_on_mt5(self):
        self.post("link", accounts="777")
        r = self.client.post(self.url, {"do": "link", "partner": "TEST0002", "accounts": "555 777"}, follow=True)
        self.assertContains(r, "777 is already linked to partner ID TEST0001")
        self.assertContains(self.post("link", accounts="555 999999"), "999999 is not a real USD account")
        self.assertEqual(list(PartnerAccount.objects.values_list("login", flat=True)), [777])

    def test_mt5_source_needs_a_linked_account_and_a_day_that_is_over(self):
        self.assertIn("No account is linked", self.calculate(source="mt5").context["error"])
        self.post("link", accounts="777")
        today = datetime.now(dt_timezone.utc).date().isoformat()
        self.assertIn("last day that is over", self.calculate(source="mt5", to=today).context["error"])

    # ------------------------------------------------------------ runs
    def test_the_worked_example_is_shown_and_saved(self):
        page = self.calculate()
        self.assertContains(page, "pay LP")
        self.assertContains(page, "goes into our pocket")
        self.assertContains(page, "Partner pays us: 10,000.00 USD")
        self.assertFalse(PartnerSettlement.objects.exists())                 # calculating saves nothing
        self.save(rate="80")
        run = PartnerSettlement.objects.get()
        self.assertEqual((run.partner_code, run.t_usd, run.partner_usd, run.a_usd, run.b_usd, run.check_ok),
                         ("TEST0001", D("-20000"), D("-10000"), D("-2000"), D("-8000"), True))
        self.assertEqual(run.inr_rate, D("80"))
        page = self.client.get(reverse("partner_settlement_run", args=[run.pk]))
        self.assertContains(page, "₹ -1,600,000.00")                          # the rupee figure is display only
        self.assertEqual(page.context["result"]["sheet"]["ok"], True)
        self.assertFalse(ServerOperation.objects.exists())                   # no money moved

    def test_a_split_that_is_not_100_is_not_saved(self):
        self.assertIn("must be 100%. It is 90% now.", self.calculate(b="30").context["error"])
        self.assertContains(self.save(b="30"), "must be 100%")
        self.assertFalse(PartnerSettlement.objects.exists())

    def test_the_figure_that_was_looked_at_is_the_one_saved(self):
        self.post("link", accounts="777")
        self.assertContains(self.save(source="mt5", t="", seen="-1.00"), "not the one you looked at")
        self.assertFalse(PartnerSettlement.objects.exists())
        self.save(source="mt5", t="", seen="-105.00")
        self.assertEqual(PartnerSettlement.objects.get().t_usd, D("-105.00"))

    def test_the_split_is_filled_in_from_the_last_run(self):
        self.save(c="60", a="15", b="25")
        page = self.client.get(self.url, {"partner": "TEST0001"})
        boxes = page.context["boxes"]
        self.assertEqual((boxes["c"], boxes["a"], boxes["b"]), ("60", "15", "25"))
        self.assertEqual(self.client.get(self.url, {"partner": "TEST0002"}).context["boxes"]["c"], "")

    def test_a_saved_run_cannot_be_changed_or_removed(self):
        self.save()
        run = PartnerSettlement.objects.get()
        run.t_usd = D("1")
        for change in (run.save, run.delete, lambda: PartnerSettlement.objects.update(t_usd=D("1")),
                       lambda: PartnerSettlement.objects.filter(pk=run.pk).delete()):
            with self.assertRaises(SavedRunError):
                change()
        copy = PartnerSettlement.objects.get()
        copy._state.adding = True                                            # even dressed up as new, it cannot overwrite
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            copy.save()
        self.assertEqual(PartnerSettlement.objects.get().t_usd, D("-20000"))

    def test_a_correction_is_a_new_run_that_points_at_the_old_one(self):
        self.save()
        first = PartnerSettlement.objects.get()
        self.assertContains(self.save(t="-500"), "overlap run")              # the same days are not settled twice
        self.save(t="-500", corrects=str(first.pk))
        second = PartnerSettlement.objects.get(corrects=first)
        first.refresh_from_db()
        self.assertEqual((first.t_usd, second.t_usd, PartnerSettlement.objects.count()), (D("-20000"), D("-500"), 2))
        self.assertContains(self.save(t="-9", corrects=str(first.pk)), f"already corrected by #{second.pk}")
        page = self.client.get(self.url, {"partner": "TEST0001"})
        self.assertEqual(page.context["sheet"]["result"], "-500.00")         # only the correction counts
        self.assertContains(page, f"replaced by #{second.pk}")

    def test_the_balance_sheet_adds_up_over_runs(self):
        self.save()
        earlier = (yesterday() - timedelta(days=1)).isoformat()
        self.save(**{"from": earlier, "to": earlier, "t": "3000"})
        sheet = self.client.get(self.url).context["sheet"]
        self.assertEqual((sheet["receivable"], sheet["payable"], sheet["a_net"], sheet["b_net"], sheet["ours"], sheet["partner"], sheet["total"], sheet["ok"]),
                         ("300.00", "2,000.00", "-1,700.00", "-6,800.00", "+6,800.00", "-8,500.00", "-17,000.00", True))

    # ------------------------------------------------------------ exports, privacy, access
    def test_csv_and_pdf(self):
        self.save(rate="80", note="=2+2")
        run = PartnerSettlement.objects.get()
        for url in (self.url, reverse("partner_settlement_run", args=[run.pk])):
            r = self.client.get(url, {"export": "csv"})
            head, row = list(csv.reader(StringIO(r.content.decode("utf-8-sig"))))[:2]
            line = dict(zip(head, row))
            self.assertEqual((line["Partner ID"], line["Result T (USD)"], line["A-book (USD)"], line["A-book receive/pay"], line["Check"]),
                             ("TEST0001", "-20000.00", "-2000.00", "pay LP", "OK"))
            self.assertEqual((line["B-book (INR)"], line["Note"]), ("-640000.00", "'=2+2"))
            pdf = self.client.get(url, {"export": "pdf"})
            self.assertEqual(pdf["Content-Type"], "application/pdf")
            self.assertTrue(pdf.content.startswith(b"%PDF-1.4"))
            self.assertTrue(pdf.content.rstrip().endswith(b"%%EOF"))
            self.assertIn(b"TEST0001", pdf.content)
            self.assertIn(b"payable to LP 2,000.00", pdf.content)

    def test_the_partner_is_shown_by_id_only(self):
        self.post("link", accounts="777")
        self.save(source="mt5", t="", seen="-105.00")
        run = PartnerSettlement.objects.get()
        for url, data in ((self.url, {"partner": "TEST0001", "calc": "1"}), (reverse("partner_settlement_run", args=[run.pk]), {}),
                          (self.url, {"export": "csv"}), (self.url, {"export": "pdf"})):
            body = self.client.get(url, data).content
            self.assertNotIn(b"Name1", body)
            self.assertNotIn(b"Hidden", body)

    def test_only_the_desk_login_gets_in(self):
        self.client.logout()
        self.client.force_login(person("office.user"))
        for url in (self.url, reverse("partner_settlement_run", args=[1])):
            self.assertIn(reverse("settlement_login"), self.client.get(url).url)
        r = self.client.post(self.url, {"do": "link", "partner": "TEST0001", "accounts": "777"})
        self.assertIn(reverse("settlement_login"), r.url)
        self.assertFalse(PartnerAccount.objects.exists())
