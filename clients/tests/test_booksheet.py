"""The A-book / B-book sheet: the balance tally, the split by the typed %, saved sheets that never count a day twice."""

import csv
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from io import StringIO

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import BookSheet, ServerOperation
from clients.settlement import split
from clients.tests.test_desk import Base
from clients.tests.test_settlement import person
from mt5.manager_service import DealInfo, _FAKE_ACCOUNTS


def yesterday():
    return datetime.now(dt_timezone.utc).date() - timedelta(days=1)


def deal(n, when, action, profit, swap=0.0, commission=0.0):
    return DealInfo(ticket=n, time=when, action=action, entry=1 if action < 2 else 0, symbol="EURUSD" if action < 2 else "", volume_lots=1.0,
                    price=1.1, profit=profit, swap=swap, commission=commission, comment="")


@override_settings(CRM_MT5_FAKE="1")
class BookSheetTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        noon = int(datetime.combine(yesterday(), datetime.min.time(), tzinfo=dt_timezone.utc).timestamp()) + 43200
        # 777 (a CRM client): lost 100, swap -2, commission -3, deposited 50 yesterday; a trade of today must not be on yesterday's sheet
        _FAKE_ACCOUNTS[777]["deals"] = [deal(1, noon, 0, -100.0, -2.0, -3.0), deal(2, noon, 2, 50.0), deal(3, int(time.time()), 0, 7.0)]
        _FAKE_ACCOUNTS[777]["balance"] = 107.0
        _FAKE_ACCOUNTS[555]["deals"] = [deal(4, noon, 1, 40.0)]
        self.settler = person("sam", "Settlement desk")
        self.client.force_login(self.settler)
        self.url = reverse("pl_sheet")
        self.days = {"from": yesterday().isoformat(), "to": yesterday().isoformat()}

    def rows(self, **extra):
        r = self.client.get(self.url, {"show": "1", **self.days, **extra})
        return {x["login"]: x for x in r.context["rows"] or []}

    def save(self, percents, **extra):
        data = {**self.days, **{f"a_{login}": pct for login, pct in percents.items()}, **extra}
        return self.client.post(self.url, data, follow=True)

    def test_the_tally_of_each_account_adds_up(self):
        rows = self.rows()
        a = rows[777]
        self.assertEqual((a["opening"], a["deposits"], a["withdrawals"], a["pl"], a["other"], a["closing"]), (155.0, 50.0, 0.0, -105.0, 0.0, 100.0))
        self.assertEqual((rows[555]["opening"], rows[555]["pl"], rows[555]["closing"]), (60.0, 40.0, 100.0))
        for r in rows.values():
            self.assertAlmostEqual(r["opening"] + r["deposits"] - r["withdrawals"] + r["pl"] + r["other"], r["closing"], places=2)
        self.assertEqual(list(self.rows(accounts="555")), [555])
        self.assertEqual(sorted(self.rows(group="REAL")), [555, 777])
        self.assertEqual(self.rows(group="no-such"), {})

    def test_the_split_always_adds_up_to_the_cent(self):
        for pl, pct in ((-105.0, Decimal("10")), (0.05, Decimal("50")), (-33.33, Decimal("33.33")), (40.0, Decimal("0")), (40.0, Decimal("100"))):
            a, b = split(pl, pct)
            self.assertEqual(Decimal(str(a)) + Decimal(str(b)), Decimal(str(pl)).quantize(Decimal("0.01")))
        self.assertEqual(split(-105.0, Decimal("10")), (-10.5, -94.5))

    def test_saving_splits_by_the_typed_percent_and_keeps_the_admin(self):
        page = self.save({777: "10", 555: "0"}, reference="week 1")
        sheet = BookSheet.objects.get()
        self.assertRedirects(page, reverse("pl_sheet_saved", args=[sheet.pk]))
        self.assertEqual((sheet.actor, sheet.reference, sheet.start, sheet.end), (self.settler, "week 1", yesterday(), yesterday()))
        by = {r["login"]: r for r in sheet.rows}
        self.assertEqual((by[777]["a_pct"], by[777]["b_pct"], by[777]["a_part"], by[777]["b_part"]), (10.0, 90.0, -10.5, -94.5))
        self.assertEqual((by[555]["a_part"], by[555]["b_part"]), (0.0, 40.0))
        t = page.context["totals"]
        self.assertEqual((t["pl"], t["a_part"], t["b_part"], t["we_have"], t["closing"], t["accounts"]), (-65.0, -10.5, -54.5, 54.5, 200.0, 2))
        self.assertContains(page, f"by admin #{self.settler.pk}")
        self.assertEqual(_FAKE_ACCOUNTS[777]["balance"], 107.0)                       # a report: nothing moved

        got = self.client.get(reverse("pl_sheet_saved", args=[sheet.pk]) + "?csv=1")
        self.assertIn("ab-book-sheet-", got["Content-Disposition"])
        lines = list(csv.reader(StringIO(got.content.decode("utf-8").lstrip("﻿"))))
        self.assertEqual(lines[0][:4], ["Login", "Name", "MT5 group", "Start balance"])
        total = next(x for x in lines if x and x[0] == "TOTAL")
        self.assertEqual(total[-2:], ["-10.5", "-54.5"])
        self.assertIn(["B-book: we have", "54.5"], lines)
        self.assertIn(["Made by admin", f"#{self.settler.pk}"], lines)

    def test_an_account_without_a_percent_is_left_out(self):
        self.save({777: "25", 555: ""})
        self.assertEqual([r["login"] for r in BookSheet.objects.get().rows], [777])

    def test_no_day_is_counted_twice_until_the_sheet_is_cancelled(self):
        self.save({777: "10"})
        self.assertContains(self.save({777: "20"}), "already on sheet")
        self.assertEqual(BookSheet.objects.count(), 1)
        self.assertEqual(self.rows()[777]["a_pct"], "10")                             # the % is remembered
        later = self.client.get(self.url)
        self.assertEqual(later.context["start"], yesterday())                          # nothing left after the last sheet but not past "to"
        self.save({555: "0"})                                                          # another account may still take these days
        self.assertEqual(BookSheet.objects.count(), 2)
        first = BookSheet.objects.order_by("pk").first()
        self.client.post(reverse("pl_sheet_saved", args=[first.pk]), {"do": "cancel"})
        first.refresh_from_db()
        self.assertEqual((first.cancelled_by, bool(first.cancelled_at)), (self.settler, True))
        self.save({777: "20"})
        self.assertEqual(BookSheet.objects.count(), 3)

    def test_refusals_save_nothing(self):
        today = datetime.now(dt_timezone.utc).date().isoformat()
        for percents, extra, why in (({777: "101"}, {}, "from 0 to 100"), ({777: "-1"}, {}, "from 0 to 100"), ({777: "ten"}, {}, "not a percentage"),
                                     ({}, {}, "at least one account"), ({999: "10"}, {}, "not a real USD account"),
                                     ({777: "10"}, {"to": today}, "yesterday or earlier")):
            self.assertContains(self.save(percents, **extra), why)
        self.assertFalse(BookSheet.objects.exists())

    def test_settlements_made_in_the_days_are_shown(self):
        for action, amount in (("settle_cr", "30"), ("settle_dr", "12")):
            op = ServerOperation.objects.create(login=777, action=action, amount=Decimal(amount), reference="r", actor=self.settler)
            ServerOperation.objects.filter(pk=op.pk).update(at=datetime.combine(yesterday(), datetime.min.time(), tzinfo=dt_timezone.utc) + timedelta(hours=12))
        ServerOperation.objects.create(login=777, action="settle_cr", amount=Decimal("5"), reference="today", actor=self.settler)
        self.assertEqual(self.rows()[777]["settled"], 18.0)

    def test_only_the_settlement_people_get_in(self):
        self.save({777: "10"})
        pk = BookSheet.objects.get().pk
        self.client.force_login(person("fin", "Finance"))
        for url in (self.url, reverse("pl_sheet_saved", args=[pk])):
            self.assertEqual(self.client.get(url).status_code, 302)
        self.client.post(reverse("pl_sheet_saved", args=[pk]), {"do": "cancel"})
        self.assertIsNone(BookSheet.objects.get().cancelled_at)
        self.client.force_login(self.owner)                                     # nor the CRM owner: the desk has its own login
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.settler)
        self.assertContains(self.client.get(self.url), f"#{pk}")
