"""A-book / B-book profit on Live P/L (real accounts only, with a date range from MT5's deals), the three separate tick boxes
on All MT5 accounts, and setting each group's book on Group mapping."""

import time
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.tests import test_all_mt5_views as _views_tests
from mt5.manager_service import _FAKE_ACCOUNTS, DealInfo
from mt5.models import GroupMapping, MT5Group


def _credit_deal(n, amount):
    return DealInfo(ticket=n, time=int(time.time()) - 3600, action=3, entry=0, symbol="", volume_lots=0.0, price=0.0, profit=amount,
                    swap=0.0, commission=0.0, comment="")


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class BookProfitTests(TestCase):
    setUp = _views_tests.AccountTypeGroupAndPeriodTests.setUp            # real A-book 60002 (300), real B-book 60001 (500), demo 60003 (10,000), with deals yesterday
    logins = _views_tests.AccountTypeGroupAndPeriodTests.logins

    def dates(self):
        today = timezone.localdate()
        return {"from": str(today - timedelta(days=7)), "to": str(today)}

    def feed(self, **params):
        return self.client.get(reverse("live_pnl_json"), {"scope": "everyone", **params}).json()

    def test_every_real_account_has_its_book_and_demo_is_left_out(self):
        d = self.feed()
        books = {r["login"]: (r["kind"], r["book"]) for r in d["rows"]}
        self.assertEqual(books[60001], ("real", "B"))
        self.assertEqual(books[60002], ("real", "A"))
        self.assertEqual(books[60003], ("demo", ""))
        per = {b["book"]: b for b in d["books"]}
        self.assertEqual(list(per), ["A", "B", "mixed", "unset"])
        self.assertEqual((per["A"]["accounts"], per["A"]["balance"]), (1, 300.0))
        self.assertEqual((per["B"]["accounts"], per["B"]["balance"]), (1, 500.0))
        self.assertEqual(sum(b["accounts"] for b in d["books"]), 2)              # the demo account is in no book
        self.assertNotIn("period", d)                                              # no dates: MT5 deals are not read

    def test_closed_profit_per_book_for_the_dates(self):
        d = self.feed(**self.dates())
        per = {b["book"]: b for b in d["books"]}
        self.assertEqual((per["B"]["period_pl"], per["B"]["period_trades"], per["B"]["period_deposits"]), (117.0, 1, 1000.0))
        self.assertEqual((per["A"]["period_pl"], per["A"]["period_withdrawals"]), (-50.0, 100.0))
        self.assertEqual(sum(b["period_pl"] for b in d["books"]), 67.0)            # the demo's 5,000 closed profit is not counted
        self.assertEqual(d["period"]["from"], self.dates()["from"])
        rows = {r["login"]: r for r in d["rows"]}
        self.assertEqual(rows[60001]["period"]["pl"], 117.0)

    def test_a_group_with_no_book_still_counts_as_book_not_set(self):
        g = MT5Group.objects.create(name=r"real\B\Std\NOBOOK", currency="USD", present_in_last_import=True, account_count=1)
        GroupMapping.objects.create(group=g, kind="live", book="")
        _FAKE_ACCOUNTS[60009] = {"name": "Nob", "email": "", "group": g.name, "leverage": 100, "balance": 40.0, "credit": 0.0, "deals": []}
        per = {b["book"]: b for b in self.feed()["books"]}
        self.assertEqual((per["unset"]["accounts"], per["unset"]["balance"]), (1, 40.0))
        r = self.client.get(reverse("live_pnl"))
        self.assertEqual(r.context["unset_books"], 1)
        self.assertContains(r, "real group(s) with accounts have no book set")

    def test_groups_on_mt5_but_not_imported_are_named(self):
        self.assertIn(r"demo\Practice", self.feed()["groups_not_in_crm"])         # the demo group is on MT5 but not in the group list
        self.assertNotIn(r"real\X\AA-A", self.feed()["groups_not_in_crm"])

    def test_page_with_dates_shows_the_book_table_and_boxes(self):
        r = self.client.get(reverse("live_pnl"), self.dates())
        self.assertEqual(r.status_code, 200)
        for text in ("A-book and B-book", "Fetch from MT5", "Accounts with credit only", "CRM clients only", "Show credit figures",
                     "Sort books by", 'value="real" checked', "Closed P/L</th>"):
            self.assertContains(r, text)
        self.assertNotContains(self.client.get(reverse("live_pnl")), "Closed P/L</th>")

    def test_three_separate_boxes_on_all_mt5_accounts(self):
        _FAKE_ACCOUNTS[60001]["credit"] = 25.0
        _FAKE_ACCOUNTS[60002]["deals"].append(_credit_deal(90, 40.0))
        cache.clear()
        self.assertEqual(self.logins(credit="1"), [60001])                          # holds credit now
        self.assertEqual(self.logins(crm="1"), [])                                  # no CRM clients in this set
        self.assertEqual(self.logins(credmove="1", **self.dates()), [60002])         # credit given in the dates
        self.assertEqual(self.logins(credmove="1"), [60001, 60002, 60003])          # no dates: the box does nothing
        r = self.client.get(reverse("staff_mt5_users"), {"credit": "1", "sort": "credit"})
        self.assertContains(r, 'name="credit" value="1" checked')
        self.assertContains(r, "Credit given or removed in the dates")

    def test_group_mapping_lists_and_filters_each_book(self):
        g = MT5Group.objects.create(name=r"real\B\Std\NOBOOK", currency="USD", present_in_last_import=True, account_count=3)
        GroupMapping.objects.create(group=g, kind="live", book="")
        r = self.client.get(reverse("group_mapping"))
        c = r.context["group_counts"]
        self.assertEqual((c["book_A"], c["book_B"], c["book_mixed"], c["book_unset"], c["book_unset_accounts"]), (1, 1, 0, 1, 3))
        names = lambda resp: sorted(grp.name for _, grp in resp.context["rows"])  # noqa: E731
        self.assertEqual(names(self.client.get(reverse("group_mapping"), {"kind": "live", "book": "unset"})), [r"real\B\Std\NOBOOK"])
        self.assertEqual(names(self.client.get(reverse("group_mapping"), {"kind": "live", "book": "B"})), [r"real\X\BB-B"])
        self.assertContains(r, "Real groups with no book")

    def test_the_dates_summary_reads_in_plain_words(self):
        _FAKE_ACCOUNTS[60002]["deals"].append(_credit_deal(91, 40.0))
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", **self.dates()})
        t = r.context["totals"]
        self.assertEqual((t["period_pl_abs"], t["period_net_abs"], t["period_credit_net"], t["period_days"]), (67.0, 900.0, 40.0, 8))
        self.assertEqual(round(t["close_open"] + t["close_deposits"] - t["close_withdrawals"] + t["close_pl"] + t["close_other"], 2), t["close_balance"])
        for text in ("How the clients' balance moved", "Clients won in trading", "$67", "$1,000", "$100", "$40 given", "trades closed", "demo left out",
                     "Open trades now: floating P/L", "Client money"):
            self.assertContains(r, text)

    def test_closing_balance_on_the_last_day(self):
        today = timezone.localdate()
        end = today - timedelta(days=10)
        _FAKE_ACCOUNTS[60002]["deals"].append(_credit_deal(92, 40.0))          # credit given after that day
        _FAKE_ACCOUNTS[60002]["credit"] = 40.0
        _FAKE_ACCOUNTS[60002]["deals"].append(DealInfo(ticket=93, time=int(time.time()) - 15 * 86400, action=4, entry=0, symbol="", volume_lots=0.0,
                                                       price=0.0, profit=-5.0, swap=0.0, commission=0.0, comment=""))   # a charge inside the dates
        _FAKE_ACCOUNTS[60004] = {"name": "New", "email": "", "group": r"real\X\AA-A", "leverage": 100, "balance": 75.0, "credit": 0.0, "deals": [],
                                 "registration": int(time.time()) - 86400}            # opened after that day
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "from": str(end - timedelta(days=30)), "to": str(end), "sort": "close"})
        rows = {x["login"]: x["close"] for x in r.context["rows"]}
        # 60001 today 500; after the last day: deposit 1000, commission -3, closed +120 -> 500 - 1117; in the dates: closed +999
        self.assertEqual(rows[60001], {"balance": -617.0, "credit": 0.0, "open": -1616.0, "other": 0.0})
        # 60002 today 300 and credit 40; after the last day: -50 closed, -100 withdrawn, +40 credit; in the dates: a -5 charge
        self.assertEqual(rows[60002], {"balance": 450.0, "credit": 0.0, "open": 455.0, "other": -5.0})
        self.assertIsNone(rows[60004])
        t = r.context["totals"]
        self.assertEqual((t["close_balance"], t["close_credit"], t["close_accounts"], t["close_later"]), (-167.0, 0.0, 2, 1))
        # the statement adds up: opening + deposits - withdrawals + P/L + other = closing
        self.assertEqual(round(t["close_open"] + t["close_deposits"] - t["close_withdrawals"] + t["close_pl"] + t["close_other"], 2), t["close_balance"])
        self.assertEqual((t["close_open"], t["close_pl"], t["close_other"]), (-1161.0, 999.0, -5.0))
        self.assertEqual([x["login"] for x in r.context["rows"]][:2], [60002, 60001])  # highest closing balance first
        self.assertContains(r, "Balance on")
        self.assertContains(r, "money in")
        self.assertContains(r, "opened after")
        # a last day of today: the closing balance is today's balance, no extra MT5 read
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", **self.dates()})
        self.assertEqual({x["login"]: x["close"]["balance"] for x in r.context["rows"] if x["close"]}[60001], 500.0)

    def test_whole_dollars_put_the_minus_before_the_dollar(self):
        from trading.templatetags.dict_extras import usd0
        self.assertEqual([usd0(x) for x in (-118.5, 14332.5, 0, -0.4, 1234567.49)], ["−$119", "$14,333", "$0", "$0", "$1,234,567"])

    def test_live_floating_pl_in_the_dates_summary(self):
        from mt5.manager_service import _FAKE_POSITIONS, PositionInfo
        _FAKE_POSITIONS[60001] = [PositionInfo(1, "EURUSD", "buy", 1.0, 1.1, 1.2, -12.5, 0.0, 0, 60001)]
        _FAKE_POSITIONS[60003] = [PositionInfo(2, "EURUSD", "buy", 1.0, 1.1, 1.2, 99.0, 0.0, 0, 60003)]     # demo: left out
        self.addCleanup(_FAKE_POSITIONS.clear)
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", **self.dates()})
        t = r.context["totals"]
        self.assertEqual((t["usd_positions"], t["usd_in_market"], t["profit"]), (1, 1, -12.5))        # the demo's open trade is left out
        self.assertEqual(t["equity"], round(t["balance"] + t["credit"] + t["profit"], 2))               # balance + credit + floating = equity
        self.assertContains(r, "Open trades now: floating P/L")
        self.assertContains(r, "−$13")                                         # -12.5 rounds to -13
        self.assertTrue(t["close_is_now"])                                           # the last day is today
        self.assertContains(r, "equity now")
        self.assertEqual(t["close_balance"], t["balance"])                           # today: the closing balance is the balance now
        past = timezone.localdate() - timedelta(days=3)
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "from": str(past - timedelta(days=5)), "to": str(past)})
        self.assertContains(r, "Open trades now: floating P/L")                      # live floating shows for past dates too

    def test_client_money_is_deposits_less_withdrawals_plus_pl_and_live_floating(self):
        from mt5.manager_service import _FAKE_POSITIONS, PositionInfo
        _FAKE_POSITIONS[60001] = [PositionInfo(1, "EURUSD", "buy", 1.0, 1.1, 1.2, -12.5, 0.0, 0, 60001)]
        self.addCleanup(_FAKE_POSITIONS.clear)
        cache.clear()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "sort": "money", **self.dates()})
        rows = {x["login"]: x["money"] for x in r.context["rows"]}
        self.assertEqual(rows[60001], 1104.5)            # deposit 1000 - 0 + closed 117 + floating -12.5
        self.assertEqual(rows[60002], -150.0)            # 0 - 100 + closed -50 + no open trades
        self.assertEqual(r.context["totals"]["money"], 954.5)
        self.assertEqual([x["login"] for x in r.context["rows"]], [60001, 60002])
        self.assertContains(r, "deposits &minus; withdrawals + trading + floating now")
        self.assertContains(r, "-150.00")
