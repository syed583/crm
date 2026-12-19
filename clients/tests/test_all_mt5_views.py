"""Every MT5 group and every MT5 account shows in the CRM, read only: groups with or without a product,
accounts of CRM clients and accounts that exist only on MT5, with search and filters on both pages."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, TradingAccount
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, _FAKE_POSITIONS, PositionInfo
from mt5.models import GroupMapping, ProductTier
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class AllGroupsAndAccountsTests(TestCase):
    def setUp(self):
        cache.clear()
        import_groups(SAMPLE, "json")
        names = [g["name"] for g in SAMPLE["groups"]]
        self.mapped_name, self.loose_name = names[0], names[1]
        self.mapped = GroupMapping.objects.get(group__name=self.mapped_name)
        self.mapped.product = ProductTier.objects.create(name="Standard STG Test")
        self.mapped.kind = "live"
        self.mapped.save()
        self.loose = GroupMapping.objects.get(group__name=self.loose_name)
        GroupMapping.objects.exclude(pk=self.mapped.pk).update(product=None)
        u = get_user_model().objects.create_user("bob", password="p" * 12, first_name="Bob", last_name="Khan", email="bob@x.io")
        self.c = Client.objects.create(user=u, country="AE", phone="+971500000", kyc_status="approved")
        _FAKE_ACCOUNTS[881001] = {"name": "Bob Khan", "email": "bob@x.io", "group": self.mapped_name, "leverage": 100, "balance": 1000.0, "credit": 50.0, "deals": []}
        _FAKE_ACCOUNTS[881002] = {"name": "Walk In", "email": "", "group": self.loose_name, "leverage": 200, "balance": 20.0, "credit": 0.0, "deals": []}
        TradingAccount.objects.create(client=self.c, login=881001, group=self.mapped.group, product=self.mapped.product, kind="live", leverage=100, backend="fake")
        _FAKE_POSITIONS[881001] = [PositionInfo(1, "EURUSD", "buy", 1.0, 1.1, 1.2, -12.5, 0.0, 0, 881001)]
        for k in (881001, 881002):
            self.addCleanup(_FAKE_ACCOUNTS.pop, k, None)
        self.addCleanup(_FAKE_POSITIONS.pop, 881001, None)
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))

    # ---------------------------------------------------------------- groups

    def test_every_group_shows_on_one_page_with_a_no_product_label(self):
        r = self.client.get(reverse("group_mapping"))
        present = GroupMapping.objects.filter(group__present_in_last_import=True).count()
        self.assertEqual(len(r.context["rows"]), present)                  # nothing hidden, nothing on a second page
        self.assertEqual(r.context["pages"], 1)
        self.assertEqual(r.context["group_counts"]["shown"], present)
        self.assertEqual(r.context["group_counts"]["mapped"], 1)
        self.assertEqual(r.context["group_counts"]["no_product"], present - 1)
        self.assertContains(r, "No product &middot;")

    def test_group_filters_mapped_no_product_and_live_demo(self):
        r = self.client.get(reverse("group_mapping"), {"status": "mapped"})
        self.assertEqual([g.name for _, g in r.context["rows"]], [self.mapped_name])
        r = self.client.get(reverse("group_mapping"), {"status": "no_product"})
        self.assertNotIn(self.mapped_name, [g.name for _, g in r.context["rows"]])
        self.assertIn(self.loose_name, [g.name for _, g in r.context["rows"]])
        r = self.client.get(reverse("group_mapping"), {"kind": "live"})
        self.assertTrue(all(f.instance.kind == "live" for f, _ in r.context["rows"]))

    def test_group_search_by_crm_client_name_and_email(self):
        for q in ("bob khan", "bob@x.io", "881001"):
            r = self.client.get(reverse("group_mapping"), {"user": q})
            self.assertEqual([g.name for _, g in r.context["rows"]], [self.mapped_name])

    def test_saving_every_group_at_once_fits_the_form_limit(self):
        from django.conf import settings
        present = GroupMapping.objects.filter(group__present_in_last_import=True).count()
        self.assertGreaterEqual(settings.DATA_UPLOAD_MAX_NUMBER_FIELDS, 400 * 8)
        self.assertGreater(400, present)

    # ---------------------------------------------------------------- accounts

    def test_every_account_with_pl_status_and_product(self):
        r = self.client.get(reverse("staff_mt5_users"))
        self.assertEqual(r.status_code, 200)
        logins = {row["login"] for row in r.context["rows"]}
        self.assertTrue({881001, 881002} <= logins)
        self.assertEqual(r.context["views"]["all"], len(_FAKE_ACCOUNTS))
        row = next(x for x in r.context["rows"] if x["login"] == 881001)
        self.assertEqual((row["profit"], row["status"], row["product"].name), (-12.5, "active", "Standard STG Test"))
        self.assertContains(r, "-12.50")
        self.assertContains(r, "No product")

    def test_open_positions_per_account_and_in_total(self):
        r = self.client.get(reverse("staff_mt5_users"), {"sort": "positions"})
        row = next(x for x in r.context["rows"] if x["login"] == 881001)
        self.assertEqual((row["positions"], row["lots"]), (1, 1.0))
        self.assertEqual(r.context["rows"][0]["login"], 881001)                    # most open positions first
        self.assertGreaterEqual(r.context["totals"]["positions"], 1)
        self.assertContains(r, "Open positions")
        self.assertContains(r, "(1.00 lots)")
        r = self.client.get(reverse("staff_mt5_users"), {"mapped": "no"})        # the total follows the filter
        self.assertNotIn(881001, [x["login"] for x in r.context["rows"]])
        self.assertEqual(r.context["totals"]["positions"], sum(x["positions"] for x in r.context["rows"]))

    def test_positions_missing_from_the_group_request_are_read_one_by_one(self):
        from unittest import mock
        from mt5.manager_service import FakeManagerService
        cache.clear()
        with mock.patch.object(FakeManagerService, "positions_in_group", lambda self, group: []):
            r = self.client.get(reverse("staff_mt5_users"))
        row = next(x for x in r.context["rows"] if x["login"] == 881001)
        self.assertEqual((row["positions"], row["profit"]), (1, -12.5))

    def test_crm_view_shows_client_details(self):
        r = self.client.get(reverse("staff_mt5_users"), {"view": "crm"})
        self.assertEqual([x["login"] for x in r.context["rows"]], [881001])
        for text in ("Bob Khan", "bob@x.io", f"User ID {self.c.user_id}", "+971500000", "KYC approved"):
            self.assertContains(r, text)
        self.assertNotContains(r, "881002")

    def test_mt5_only_view_notes_no_email_on_file(self):
        r = self.client.get(reverse("staff_mt5_users"), {"view": "mt5only"})
        logins = [x["login"] for x in r.context["rows"]]
        self.assertIn(881002, logins)
        self.assertNotIn(881001, logins)
        self.assertContains(r, "No email on file in the CRM")
        self.assertEqual(r.context["views"]["crm"] + r.context["views"]["mt5only"], r.context["views"]["all"])

    def test_account_search_and_filters(self):
        for q in ("bob khan", "bob@x.io", "881001", self.mapped_name.lower()):
            r = self.client.get(reverse("staff_mt5_users"), {"q": q})
            self.assertIn(881001, [x["login"] for x in r.context["rows"]], q)
        r = self.client.get(reverse("staff_mt5_users"), {"mapped": "no"})
        self.assertNotIn(881001, [x["login"] for x in r.context["rows"]])
        self.assertIn(881002, [x["login"] for x in r.context["rows"]])
        r = self.client.get(reverse("staff_mt5_users"), {"mapped": "yes"})
        logins = [x["login"] for x in r.context["rows"]]
        self.assertIn(881001, logins)
        self.assertNotIn(881002, logins)                  # other tests may leave fake accounts behind: check only ours
        r = self.client.get(reverse("staff_mt5_users"), {"per": "all"})
        self.assertEqual(len(r.context["rows"]), r.context["views"]["all"])

    def test_pages_only_read_mt5(self):
        from mt5 import manager_service
        calls = []
        orig = manager_service.FakeManagerService.balance_operation if hasattr(manager_service, "FakeManagerService") else None
        if orig:
            manager_service.FakeManagerService.balance_operation = lambda *a, **k: calls.append(a)
            self.addCleanup(setattr, manager_service.FakeManagerService, "balance_operation", orig)
        self.client.get(reverse("staff_mt5_users"), {"view": "crm"})
        self.client.get(reverse("group_mapping"), {"user": "bob"})
        self.assertEqual(calls, [])

    def test_a_book_and_b_book_percent_of_each_mixed_account(self):
        import time
        from mt5.manager_service import DealInfo

        def deal(ticket, lots, gateway):
            return DealInfo(ticket=ticket, time=int(time.time()) - 3600, action=0, entry=0, symbol="EURUSD", volume_lots=lots, price=1.1, profit=0.0,
                            swap=0.0, commission=0.0, comment="", price_gateway=gateway)

        self.mapped.book = "mixed"
        self.mapped.save()
        _FAKE_ACCOUNTS[881001]["deals"] += [deal(1, 3.0, 1.1), deal(2, 1.0, 0.0)]
        url = reverse("staff_mt5_users")
        page = self.client.get(url, {"type": "real_mixed"})                                       # no dates: the last 30 days
        row = next(r for r in page.context["rows"] if r["login"] == 881001)
        self.assertEqual((row["ab"]["a_pct"], row["ab"]["b_pct"], row["ab"]["a_lots"], row["ab"]["lots"]), (75.0, 25.0, 3.0, 4.0))
        self.assertEqual((page.context["ab"]["a_pct"], page.context["ab"]["b_pct"]), (75.0, 25.0))
        self.assertContains(page, "A-book 75.0%")
        self.assertContains(page, "last 30 days")
        day = time.strftime("%Y-%m-%d", time.gmtime())
        dated = self.client.get(url, {"from": day, "to": day, "q": "bob"})
        self.assertContains(dated, "B-book 25.0%")
        csv_file = self.client.get(url, {"type": "real_mixed", "export": "csv"}).content.decode("utf-8-sig")
        self.assertIn("A-book lots,B-book lots,A-book %,B-book %", csv_file)
        self.assertIn(",3.0,1.0,75.0,25.0", csv_file)
        self.assertIsNone(self.client.get(url).context["ab"])                                     # neither: nothing is read for it

    def test_a_book_and_b_book_accounts_follow_group_mapping(self):
        import time
        from mt5.manager_service import DealInfo

        def deal(ticket, lots, gateway):
            return DealInfo(ticket=ticket, time=int(time.time()) - 3600, action=0, entry=0, symbol="EURUSD", volume_lots=lots, price=1.1, profit=0.0,
                            swap=0.0, commission=0.0, comment="", price_gateway=gateway)

        _FAKE_ACCOUNTS[881001]["deals"] += [deal(1, 3.0, 1.1), deal(2, 1.0, 0.0)]       # MT5 has a provider price on 3 of 4 lots
        url = reverse("staff_mt5_users")
        day = time.strftime("%Y-%m-%d", time.gmtime())
        for book, type_, a_pct, odd in (("B", "real_b", 0.0, 0.0), ("A", "real_a", 100.0, 1.0)):
            cache.clear()
            self.mapped.book = book
            self.mapped.save()
            page = self.client.get(url, {"type": type_, "from": day, "to": day})
            row = next(r for r in page.context["rows"] if r["login"] == 881001)
            self.assertEqual((row["ab"]["a_pct"], row["ab"]["b_pct"], row["ab"]["odd"]), (a_pct, 100.0 - a_pct, odd), book)
            self.assertEqual((page.context["ab"]["a_pct"], page.context["ab"]["lots"]), (a_pct, 4.0), book)
            self.assertContains(page, "by its group")
            # a B-book account is never flagged; an A-book one without a provider price still is
            (self.assertContains if odd else self.assertNotContains)(page, "Check your bridge")

    def two_deals(self) -> dict:
        """A mixed account with one covered and one uncovered closing deal today; returns the page's address parameters."""
        import time
        from mt5.manager_service import DealInfo

        def deal(ticket, profit, gateway, price, **more):     # a closing sell of 1 lot opened at 1.10000: MT5's profit = price moved x 100000
            return DealInfo(ticket=ticket, time=int(time.time()) - 3600, action=1, entry=1, symbol="EURUSD", volume_lots=1.0, price=price, profit=profit,
                            comment="", price_gateway=gateway, price_position=1.1, digits=5, contract_size=100000.0, rate_profit=1.0, market_bid=price, market_ask=price + 0.0002, **more)

        self.mapped.book = "mixed"
        self.mapped.save()
        _FAKE_ACCOUNTS[881001]["deals"] += [deal(1, 100.0, 1.10105, 1.101, swap=-2.0, commission=-3.0),     # covered: the LP paid 5 more
                                            deal(2, -40.0, 0.0, 1.0996, swap=0.0, commission=-3.0, fee=-1.0)]          # not covered
        day = time.strftime("%Y-%m-%d", time.gmtime())
        return {"type": "real_mixed", "from": day, "to": day}

    def test_each_book_total_is_its_three_lines_and_the_combined_total_is_both(self):
        page = self.client.get(reverse("staff_mt5_users"), self.two_deals())
        m = page.context["money"]
        for book in ("a", "b"):
            self.assertEqual(m[book]["net"], round(m[book]["gross"] + m[book]["swap"] + m[book]["commission"], 2), book)    # commission includes fees
        self.assertEqual((m["a"]["net"], m["b"]["commission"], m["b"]["net"]), (95.0, -4.0, -44.0))
        self.assertEqual(m["combined"], round(m["a"]["net"] + m["b"]["net"], 2))
        self.assertEqual(m["combined"], page.context["totals"]["close_pl"])            # "Clients lost / won in trading" of the top row
        for text in ("A-book", "B-book", "Both books together", "+$95", "+$51", "clients won", "clients lost"):
            self.assertContains(page, text)

    def test_spread_and_slippage_are_memos_that_are_in_no_total(self):
        page = self.client.get(reverse("staff_mt5_users"), self.two_deals())
        m = page.context["money"]
        self.assertEqual((m["a"]["spread"], m["b"]["spread"], m["spread_share"]), (10.0, 10.0, 100.0))   # half of 20 points on 1 lot, each deal
        self.assertEqual((m["a"]["net"], m["b"]["net"], m["combined"], page.context["totals"]["close_pl"]), (95.0, -44.0, 51.0, 51.0))
        html = page.content.decode()
        self.assertLess(html.index('id="books"'), html.index('id="memos"'))          # the memos come after the totals, in their own small table
        for text in ("Spread (memo)", "approximate, includes our markup, already inside trade profit", "Half the bid-ask gap per deal. Covers deals in the period only.",
                     "Slippage (memo)", "measured against the price when the TP received the order, not the client", "Not counted yet", "of which A-book groups"):
            self.assertContains(page, text)
        for book in ("a", "b"):              # the slippage sits beside the spread, in the memo table, filled in afterwards from the bridge
            self.assertLess(html.index(f'id="spread-{book}"'), html.index(f'id="slippage-{book}"'))
            self.assertGreater(html.index(f'id="spread-{book}"'), html.index('id="combined"'))

    def test_the_company_total_of_slippage_and_markup_is_one_small_table_in_no_total(self):
        page = self.client.get(reverse("staff_mt5_users"), self.two_deals())
        m = page.context["money"]
        html = page.content.decode()
        for text in ('id="company-memo"', "Company total: slippage and markup", 'id="slip-company"', 'id="markup-a"', 'id="markup-b"', 'id="markup-company"', "Markup kept over the LP's price: A-book",
                     "Markup kept over the LP's price: B-book", "Markup, company total", "not added to any total above",
                     "pending Tools for Brokers"):
            self.assertContains(page, text)
        self.assertLess(html.index('id="memos"'), html.index('id="company-memo"'))
        self.assertEqual(m["kept_total"], round(m["kept"] + m["kept_b"], 2))                           # the company total is the A-book part and the B-book part, 100% of both
        self.assertEqual((m["a"]["net"], m["b"]["net"], m["combined"], page.context["totals"]["close_pl"]), (95.0, -44.0, 51.0, 51.0))        # no total moved
        self.assertNotContains(self.client.get(reverse("staff_mt5_users")), "company-memo")               # without dates there is nothing to total

    def test_spread_is_listed_for_each_group_and_book_and_adds_up_to_the_book_lines(self):
        page = self.client.get(reverse("staff_mt5_users"), self.two_deals())
        m = page.context["money"]
        rows = m["by_group"]
        self.assertEqual([(r["side"], r["lots"], r["spread"], r["mixed"], r["logins"]) for r in rows], [("a", 1.0, 10.0, True, "881001"), ("b", 1.0, 10.0, True, "881001")])
        self.assertEqual((sum(r["spread"] for r in rows if r["side"] == "a"), sum(r["spread"] for r in rows if r["side"] == "b")), (m["a"]["spread"], m["b"]["spread"]))
        self.assertEqual({r["group"] for r in rows}, {rows[0]["group"]})
        for text in ('id="group-memos"', "Spread and slippage by group (memo)", 'data-logins="881001"', 'id="rest-a"', "mixed group: split deal by deal"):
            self.assertContains(page, text)
        self.assertLess(page.content.decode().index('id="memos"'), page.content.decode().index('id="group-memos"'))

    def test_the_by_group_table_is_left_out_without_dates(self):
        self.assertNotContains(self.client.get(reverse("staff_mt5_users")), "group-memos")

    def test_the_top_block_says_in_plain_words_who_lost_and_who_gained(self):
        page = self.client.get(reverse("staff_mt5_users"), self.two_deals())
        self.assertEqual(page.context["totals"]["close_pl"], 51.0)
        self.assertContains(page, "Clients won $51")
        self.assertContains(page, "Company lost $51")
        t = page.context["totals"]                      # the three lines of the sentence are the three lines of the result
        self.assertEqual(round(t["close_gross"] + t["close_swap"] + t["close_commission_all"], 2), t["close_pl"])
        self.assertContains(page, "(fees included)")

    def test_the_slippage_answer_is_for_staff_who_handle_money_and_says_no_data_without_a_bridge(self):
        url = reverse("staff_mt5_slippage")
        got = self.client.get(url, {"from": "2026-09-01", "to": "2026-09-03"})
        self.assertEqual(got.status_code, 200)
        self.assertIn("nodata", got.json())                                  # no bridge set up here: "No data", not an error
        self.assertIn("dates", self.client.get(url, {"from": "x", "to": "2026-09-03"}).json()["nodata"])
        self.assertIn("dates", self.client.get(url, {"from": "2026-09-05", "to": "2026-09-03"}).json()["nodata"])
        self.assertIn("dates", self.client.get(url).json()["nodata"])                  # no dates at all: still a plain answer, not an error
        self.client.logout()
        self.assertNotEqual(self.client.get(url, {"from": "2026-09-01", "to": "2026-09-03"}).status_code, 200)

    def test_the_account_table_adds_up_to_the_balance_card_and_the_books(self):
        page = self.client.get(reverse("staff_mt5_users"), self.two_deals())
        st, t, m = page.context["settlement"], page.context["totals"], page.context["money"]
        total = st["total"]
        self.assertTrue(st["rows"])
        for key, summary in (("deposits", t["close_deposits"]), ("withdrawals", t["close_withdrawals"]), ("result", t["close_pl"]), ("open", t["close_open"]),
                             ("close", t["close_balance"]), ("other", t["close_other"]), ("gross", t["close_gross"]), ("swap", t["close_swap"]),
                             ("commission", t["close_commission_all"])):
            self.assertAlmostEqual(total[key], summary, places=2, msg=key)
        self.assertAlmostEqual(total["result"], m["combined"], places=2)                          # the books' combined total is the table's result
        self.assertAlmostEqual(total["company"], -total["result"], places=2)
        for x in st["rows"]:                                                                      # each line: three parts make the client result
            self.assertAlmostEqual(x["gross"] + x["swap"] + x["commission"], x["result"], places=2)
        # the balance bridge of the whole table: opening + deposits - withdrawals + client result + other = closing, within 0.50
        self.assertLessEqual(abs(total["open"] + total["deposits"] - total["withdrawals"] + total["result"] + total["other"] - total["close"]), 0.50)
        self.assertContains(page, 'id="settlement-total"')

    def test_the_memos_are_in_no_total_of_the_table(self):
        from django.core.cache import cache
        params = self.two_deals()
        first = self.client.get(reverse("staff_mt5_users"), params)
        totals = {k: first.context["settlement"]["total"][k] for k in ("result", "company", "close", "gross", "swap", "commission")}
        books = {k: first.context["money"][k]["net"] for k in ("a", "b")}
        spread = first.context["settlement"]["total"]["spread"]
        for d in _FAKE_ACCOUNTS[881001]["deals"][-2:]:                  # the bank's quote gets much wider: the spread memo grows, the money does not move
            d.market_ask += 0.0050
        cache.clear()
        again = self.client.get(reverse("staff_mt5_users"), params)
        self.assertGreater(again.context["settlement"]["total"]["spread"], spread + 1)
        self.assertEqual({k: again.context["settlement"]["total"][k] for k in totals}, totals)
        self.assertEqual({k: again.context["money"][k]["net"] for k in ("a", "b")}, books)
        self.assertEqual(again.context["money"]["combined"], first.context["money"]["combined"])

    def test_the_csv_has_the_same_lines_and_totals_as_the_page_and_opens_in_excel(self):
        import csv, io
        params = self.two_deals()
        page = self.client.get(reverse("staff_mt5_users"), params)
        st = page.context["settlement"]
        got = self.client.get(reverse("staff_mt5_users"), {**params, "export": "settlement"})
        self.assertEqual(got.status_code, 200)
        raw = got.content
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "a mark at the start so Excel reads it as UTF-8")
        lines = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        head, body = lines[0], lines[1:1 + len(st["rows"])]
        total = lines[1 + len(st["rows"])]
        self.assertEqual(head[:3], ["Login", "Name", "Book"])
        self.assertEqual(head[-7:], ["Slippage (memo)", "Difference (check)", "Group", "Lots", "Fees (inside commission)", "Credit given", "Credit removed"])
        self.assertEqual(total[0], "TOTAL")
        self.assertEqual(len(body), len(st["rows"]))
        col = {h: i for i, h in enumerate(head)}
        for key, name in (("deposits", "Deposits"), ("withdrawals", "Withdrawals"), ("gross", "Trade profit"), ("swap", "Swap"), ("commission", "Commission (fees included)"),
                          ("other", "Other"), ("result", "Client result"), ("company", "Company result"), ("spread", "Spread (memo)"),
                          ("diff", "Difference (check)"), ("lots", "Lots"), ("fees", "Fees (inside commission)"), ("credit_in", "Credit given"), ("credit_out", "Credit removed")):
            self.assertAlmostEqual(float(total[col[name]]), st["total"][key], places=2, msg=name)
            self.assertAlmostEqual(sum(float(r[col[name]]) for r in body), st["total"][key], places=1, msg=name)         # and the lines add up to it
        self.assertEqual([r[0] for r in body], [str(x["login"]) for x in st["rows"]])
        self.assertIn("Spread and slippage are approximate and are in no total", raw.decode("utf-8-sig"))

    def test_the_csv_is_only_for_staff_who_handle_money(self):
        params = {**self.two_deals(), "export": "settlement"}
        self.client.logout()
        self.assertNotEqual(self.client.get(reverse("staff_mt5_users"), params).status_code, 200)

    def test_the_page_says_the_totals_already_include_spread_and_slippage(self):
        page = self.client.get(reverse("staff_mt5_users"), self.two_deals())
        self.assertContains(page, "already include the spread and the slippage")
        self.assertContains(page, "not added a second time")

    def test_the_page_says_nothing_about_paying_the_liquidity_provider(self):
        page = self.client.get(reverse("staff_mt5_users"), self.two_deals())
        for text in ("Pay your LP", "from your LP", "You keep from the clients", "You pay the clients", "price markup", "LP statement", "who pays whom", "goes to the LP"):
            self.assertNotContains(page, text)

    def test_the_balance_card_splits_trading_into_a_book_and_b_book(self):
        url = reverse("staff_mt5_users")
        params = self.two_deals()
        day = params["from"]
        page = self.client.get(url, params)
        m = page.context["money"]
        self.assertEqual((m["a"]["gross"], m["a"]["swap"], m["a"]["commission"], m["a"]["net"]), (100.0, -2.0, -3.0, 95.0))
        self.assertEqual((m["b"]["gross"], m["b"]["commission"], m["b"]["net"], m["yours"]), (-40.0, -4.0, -44.0, 44.0))
        self.assertEqual((m["trusted"], m["kept"], m["with_lp"]), (True, 5.0, 105.0))
        self.assertEqual(round(m["a"]["net"] + m["b"]["net"], 2), page.context["totals"]["close_pl"])
        for book, a_net, b_net in (("B", 0.0, 51.0), ("A", 51.0, 0.0)):                             # Group mapping decides these
            cache.clear()
            self.mapped.book = book
            self.mapped.save()
            m = self.client.get(url, {"type": "real", "from": day, "to": day, "q": "bob"}).context["money"]
            self.assertEqual((m["a"]["net"], m["b"]["net"]), (a_net, b_net), book)

    def test_check_abook_prints_each_mark_by_book(self):
        import time
        from io import StringIO
        from django.core.management import call_command
        from mt5.manager_service import DealInfo
        self.mapped.book = "B"
        self.mapped.save()
        _FAKE_ACCOUNTS[881001]["deals"].append(DealInfo(ticket=1, time=int(time.time()) - 3600, action=0, entry=0, symbol="EURUSD", volume_lots=2.0,
                                                        price=1.1, profit=0.0, swap=0.0, commission=0.0, comment="", price_gateway=1.1, gateway="LP One"))
        out = StringIO()
        call_command("check_abook", stdout=out)
        line = next(x for x in out.getvalue().splitlines() if x.startswith("B-book groups"))
        self.assertEqual(line.split()[2:], ["2.00", "2.00", "2.00", "0.00"])
        self.assertIn("LP One (2.00 lots)", out.getvalue())
        self.assertIn("881001 (2.00)", out.getvalue())

    def test_cent_accounts_show_their_own_percent_but_are_not_added_to_the_total(self):
        import time
        from mt5.manager_service import DealInfo
        self.mapped.book = "mixed"
        self.mapped.save()
        self.mapped.group.currency = "CNT"
        self.mapped.group.save()
        _FAKE_ACCOUNTS[881001]["deals"].append(DealInfo(ticket=1, time=int(time.time()) - 3600, action=0, entry=0, symbol="EURUSD", volume_lots=2.0,
                                                        price=1.1, profit=0.0, swap=0.0, commission=0.0, comment="", price_gateway=1.1))
        page = self.client.get(reverse("staff_mt5_users"), {"type": "real_mixed"})
        self.assertEqual(next(r for r in page.context["rows"] if r["login"] == 881001)["ab"]["a_pct"], 100.0)
        self.assertEqual((page.context["ab"]["lots"], page.context["ab"]["others"]), (0, 1))
        self.assertContains(page, "Only accounts in another currency")
        self.assertNotContains(page, "None of these accounts traded")

    def test_no_provider_price_at_all_shows_no_percent(self):
        import time
        from mt5.manager_service import DealInfo
        _FAKE_ACCOUNTS[881001]["deals"].append(DealInfo(ticket=1, time=int(time.time()) - 3600, action=0, entry=0, symbol="EURUSD", volume_lots=1.0,
                                                        price=1.1, profit=0.0, swap=0.0, commission=0.0, comment=""))
        self.mapped.book = "mixed"
        self.mapped.save()
        page = self.client.get(reverse("staff_mt5_users"), {"type": "real_mixed"})
        self.assertContains(page, "cannot be worked out")
        self.assertNotContains(page, "B-book 100.0%")
        self.assertIsNone(next(r for r in page.context["rows"] if r["login"] == 881001)["ab"])

    def test_ticked_accounts_can_be_shown_alone_or_left_out(self):
        url = reverse("staff_mt5_users")
        every = self.client.get(url)
        self.assertContains(every, 'class="pick" value="881001"')
        self.assertContains(every, 'class="pick" value="881002"')
        only = self.client.get(url, {"pickmode": "only", "pick": "881001"})
        self.assertEqual([r["login"] for r in only.context["rows"]], [881001])
        self.assertEqual((only.context["totals"]["accounts"], only.context["totals"]["balance"], only.context["totals"]["positions"]), (1, 1000.0, 1))
        self.assertContains(only, "only the 1 account you ticked")
        self.assertContains(only, '<input type="hidden" name="pick" value="881001">', count=2)      # both filter forms keep the ticks
        hidden = self.client.get(url, {"pickmode": "hide", "pick": "881002"})
        logins = [r["login"] for r in hidden.context["rows"]]
        self.assertIn(881001, logins)
        self.assertNotIn(881002, logins)
        csv_file = self.client.get(url, {"pickmode": "only", "pick": "881001,881002", "q": "walk", "export": "csv"}).content.decode("utf-8-sig")
        self.assertIn("881002,Walk In", csv_file)                                                   # ticks and the search both apply
        self.assertNotIn("881001,Bob", csv_file)
        self.assertIn("only the 2 ticked", csv_file)
        junk = self.client.get(url, {"pickmode": "only", "pick": "abc,,-5,²"})                        # nothing usable: no filter
        self.assertEqual(junk.context["pickmode"], "")
        self.assertGreaterEqual(junk.context["totals"]["accounts"], 2)


@override_settings(CRM_MT5_FAKE="1", CRM_REQUIRE_2FA=False)
class AccountTypeGroupAndPeriodTests(TestCase):
    """Quick buttons (real, A-book, B-book, demo), one group, and the P/L of a date range read from MT5."""

    def setUp(self):
        import time
        from mt5.manager_service import DealInfo
        from mt5.models import MT5Group
        cache.clear()
        self.addCleanup(cache.clear)
        saved = dict(_FAKE_ACCOUNTS)
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        for name, book in ((r"real\X\BB-B", "B"), (r"real\X\AA-A", "A")):
            g = MT5Group.objects.create(name=name, currency="USD", present_in_last_import=True)
            GroupMapping.objects.create(group=g, kind="live", book=book)
        yesterday = int(time.time()) - 86400
        old = int(time.time()) - 40 * 86400
        deal = lambda n, t, action, entry, profit, commission=0.0: DealInfo(ticket=n, time=t, action=action, entry=entry, symbol="EURUSD",
                                                                          volume_lots=1.0, price=1.1, profit=profit, swap=0.0, commission=commission, comment="")
        _FAKE_ACCOUNTS[60001] = {"name": "Bee", "email": "", "group": r"real\X\BB-B", "leverage": 100, "balance": 500.0, "credit": 0.0,
                                 "deals": [deal(1, yesterday, 2, 0, 1000.0), deal(2, yesterday, 0, 0, 0.0, -3.0), deal(3, yesterday, 1, 1, 120.0),
                                           deal(4, old, 1, 1, 999.0)]}
        _FAKE_ACCOUNTS[60002] = {"name": "Ay", "email": "", "group": r"real\X\AA-A", "leverage": 100, "balance": 300.0, "credit": 0.0,
                                 "deals": [deal(5, yesterday, 1, 1, -50.0), deal(6, yesterday, 2, 0, -100.0)]}
        _FAKE_ACCOUNTS[60003] = {"name": "Dee", "email": "", "group": r"demo\Practice", "leverage": 100, "balance": 10000.0, "credit": 0.0,
                                 "deals": [deal(7, yesterday, 1, 1, 5000.0)]}
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss2", password="b" * 12, is_staff=True)))

    def logins(self, **params):
        return sorted(x["login"] for x in self.client.get(reverse("staff_mt5_users"), params).context["rows"])

    def test_quick_buttons(self):
        self.assertEqual(self.logins(type="real"), [60001, 60002])
        self.assertEqual(self.logins(type="real_b"), [60001])
        self.assertEqual(self.logins(type="real_a"), [60002])
        self.assertEqual(self.logins(type="demo"), [60003])
        self.assertContains(self.client.get(reverse("staff_mt5_users")), "Real, B-book")

    def test_several_boxes_at_once(self):
        r = self.client.get(reverse("staff_mt5_users"), {"type": ["real_a", "demo"]})
        self.assertEqual(sorted(x["login"] for x in r.context["rows"]), [60002, 60003])
        self.assertEqual(r.context["totals"]["balance"], 10300.0)                 # demo money counts once Demo is ticked
        self.assertEqual(self.logins(type=["real_a", "real_b"]), [60001, 60002])
        r = self.client.get(reverse("staff_mt5_users"), {"type": ["real_b", "real_a"]})
        self.assertEqual(r.context["totals"]["balance"], 800.0)                   # no demo ticked: demo money left out
        self.assertContains(r, 'name="type" value="real_a" checked')

    def test_every_real_account_is_in_exactly_one_book_box(self):
        from mt5.models import MT5Group
        g = MT5Group.objects.create(name=r"real\X\MX-10A90B", currency="USD", present_in_last_import=True)
        GroupMapping.objects.create(group=g, kind="live", book="mixed")
        _FAKE_ACCOUNTS[60004] = {"name": "Mix", "email": "", "group": g.name, "leverage": 100, "balance": 70.0, "credit": 0.0, "deals": []}
        _FAKE_ACCOUNTS[60005] = {"name": "Noset", "email": "", "group": r"real\B\Std\STG_NETT", "leverage": 100, "balance": 30.0, "credit": 0.0, "deals": []}
        cache.clear()
        self.assertEqual(self.logins(type="real_mixed"), [60004])
        self.assertEqual(self.logins(type="real_unset"), [60005])
        books = self.logins(type=["real_a", "real_b", "real_mixed", "real_unset"])
        self.assertEqual(books, self.logins(type="real"))                          # together they are all real accounts
        r = self.client.get(reverse("staff_mt5_users"))
        counts = {k: n for k, _, n in r.context["account_types"]}
        self.assertEqual((counts["real"], counts["real_a"], counts["real_b"], counts["real_mixed"], counts["real_unset"], counts["demo"]), (4, 1, 1, 1, 1, 1))

    def test_the_group_list_follows_the_ticked_boxes(self):
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real_a"})
        self.assertEqual(r.context["groups"], [r"real\X\AA-A"])
        self.assertContains(r, "A-book</option>")
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real_a", "group": r"real\X\BB-B"})
        self.assertEqual(r.context["group"], "")                                   # a group outside the ticked boxes is dropped

    def test_a_group_with_no_accounts_is_still_in_the_group_list(self):
        from mt5.models import MT5Group
        name = r"real\STG-CNT\STG-CNT-RAW-USD-B"
        GroupMapping.objects.create(group=MT5Group.objects.create(name=name, currency="CNT", present_in_last_import=True), kind="live", book="B")
        url = reverse("staff_mt5_users")
        r = self.client.get(url, {"type": "real_b"})
        self.assertEqual(r.context["groups"], [name, r"real\X\BB-B"])
        self.assertContains(r, "B-book &middot; no accounts</option>")
        self.assertNotIn(name, self.client.get(url, {"type": "real_a"}).context["groups"])       # it follows the ticked boxes
        self.assertNotIn(name, self.client.get(url, {"status": "active"}).context["groups"])     # an account filter: none of its accounts fit
        chosen = self.client.get(url, {"group": name})
        self.assertEqual((chosen.context["group"], chosen.context["rows"]), (name, []))
        self.assertContains(chosen, "is on MT5 but has no accounts")

    def test_the_check_command_agrees_with_mt5(self):
        from datetime import timedelta
        from io import StringIO
        from django.core.management import call_command
        from django.utils import timezone
        today = timezone.localdate()
        out = StringIO()
        call_command("check_account_figures", "--type", "real", "--from", str(today - timedelta(days=7)), "--to", str(today), stdout=out)
        text = out.getvalue()
        self.assertIn("Accounts chosen: 2", text)
        self.assertNotIn("DIFFERENT", text)
        self.assertIn("Closed P/L in period: page 67.00 | MT5 account by account 67.00 | same", text)
        self.assertNotIn("Bee", text)                                               # no names

    def test_one_group(self):
        self.assertEqual(self.logins(group=r"real\X\AA-A"), [60002])

    def test_with_dates_the_biggest_loser_is_on_top(self):
        from datetime import timedelta
        from django.utils import timezone
        today = timezone.localdate()
        url, days = reverse("staff_mt5_users"), {"type": "real", "from": str(today - timedelta(days=7)), "to": str(today)}
        for more in ({}, {"sort": "balance"}, {"sort": "pl_low"}):          # older links carry these two
            r = self.client.get(url, {**days, **more})
            self.assertEqual(([x["login"] for x in r.context["rows"]], r.context["sort"]), ([60002, 60001], ""), more)
        self.assertContains(r, "Biggest loss first")
        self.assertContains(r, "Credit (bonus) is not part of the balance")        # credit has its own line, not in the balance table
        by_balance = [x["balance"] for x in self.client.get(url, {**days, "sort": "top_balance"}).context["rows"]]
        self.assertEqual(by_balance, sorted(by_balance, reverse=True))

    def test_by_group_lists_every_group_with_its_totals_and_a_group_opens_its_clients(self):
        from datetime import timedelta
        from django.utils import timezone
        from mt5.models import MT5Group
        GroupMapping.objects.create(group=MT5Group.objects.create(name=r"demo\Practice", currency="USD", present_in_last_import=True), kind="demo")
        cache.clear()
        today = timezone.localdate()
        url, days = reverse("staff_mt5_users"), {"from": str(today - timedelta(days=7)), "to": str(today)}
        r = self.client.get(url, {**days, "by": "group"})
        groups = r.context["group_rows"]
        # with dates the group that lost most is on top; A-book, B-book and demo groups are all listed
        self.assertEqual([g["group"] for g in groups], [r"real\X\AA-A", r"real\X\BB-B", r"demo\Practice"])
        self.assertEqual([(g["book"], g["accounts"], g["pl"]) for g in groups[:2]], [("A", 1, -50.0), ("B", 1, 117.0)])
        self.assertEqual([(g["a_result"], g["b_result"]) for g in groups[:2]], [(-50.0, 0.0), (0.0, 117.0)])      # what each group sent to the LP and kept
        self.assertEqual(r.context["group_sums"], {"a_result": -50.0, "b_result": 117.0})
        self.assertContains(r, "A-book result")
        self.assertContains(r, "B-book result")
        self.assertRegex(r.content.decode(), r'<label class="chip[^"]*" hidden><input type="checkbox" name="type" value="real_mixed"')   # the mixed box is not shown; Real still has those accounts
        t = r.context["totals"]
        for key, total in (("balance", "balance"), ("pl", "period_pl"), ("deposits", "period_deposits"), ("money", "money")):
            self.assertAlmostEqual(sum(g[key] for g in groups if not g["demo"]), t[total], places=2, msg=key)     # demo is not in the total
        self.assertContains(r, 'id="groups"')
        self.assertNotContains(r, 'id="accounts"')
        self.assertContains(r, "group=real%5CX%5CAA-A")
        # the tab starts with every group, whatever box was ticked before
        ticked = self.client.get(url, {"type": "real_a"})
        self.assertNotIn("type=", ticked.context["by_group_query"])
        opened = self.client.get(url, {**days, "group": r"real\X\AA-A"})
        self.assertEqual([x["login"] for x in opened.context["rows"]], [60002])
        self.assertContains(opened, 'id="accounts"')

    def test_pl_of_a_date_range(self):
        from datetime import timedelta
        from django.utils import timezone
        today = timezone.localdate()
        r = self.client.get(reverse("staff_mt5_users"), {"type": "real", "from": str(today - timedelta(days=7)), "to": str(today), "sort": "pl"})
        rows = {x["login"]: x["period"] for x in r.context["rows"]}
        self.assertEqual((rows[60001]["pl"], rows[60001]["trades"], rows[60001]["deposits"]), (117.0, 1, 1000.0))   # the old deal is outside
        self.assertEqual((rows[60002]["pl"], rows[60002]["withdrawals"]), (-50.0, 100.0))
        self.assertEqual([x["login"] for x in r.context["rows"]], [60001, 60002])                                 # highest P/L first
        totals = r.context["totals"]
        self.assertEqual((totals["period_pl"], totals["period_deposits"], totals["period_withdrawals"], totals["period_net"]), (67.0, 1000.0, 100.0, 900.0))
        self.assertContains(r, "P/L in period")
        r = self.client.get(reverse("staff_mt5_users"))
        self.assertIsNone(r.context["period"])                                                                    # no dates: MT5 deals are not read


class MarkupByBookTests(TestCase):
    """The markup over the LP's price is counted 100% for each deal: A-book accounts, the A-book deals of mixed accounts, and the deals of B-book groups that carry a provider price."""

    @staticmethod
    def row(book, kept, login):
        f = {"lots": 1.0, "gross": 10.0, "swap": 0.0, "commission": -1.0, "fees": 0.0, "a_lots": 1.0 if book != "B" else 0.0, "a_gross": 10.0 if book != "B" else 0.0, "a_swap": 0.0,
             "a_commission": -1.0 if book != "B" else 0.0, "a_kept": kept, "spread": 4.0, "a_spread": 4.0 if book != "B" else 0.0, "spread_lots": 1.0, "tested": 1, "agreed": 1}
        return {"period": f, "book": book, "group": f"g-{book}", "login": login}

    def test_every_account_adds_its_markup_to_its_own_book_and_the_company_total_is_both(self):
        from clients import views_staff
        rows = [self.row("A", 100.0, 1), self.row("mixed", 5.0, 2), self.row("B", 30.0, 3)]
        m = views_staff._book_money(rows, [{"book": r["book"], "login": r["login"], "profit": 0.0} for r in rows], False)
        self.assertEqual((m["kept"], m["kept_b"], m["kept_total"]), (105.0, 30.0, 135.0))

    def test_a_mixed_account_is_split_by_the_legs_the_bridge_sent_to_each_book(self):
        from clients import views_staff
        rows = [self.row("mixed", 10.0, 7)]
        rows[0]["period"].update(lots=38.0, gross=1540.2, swap=0.0, commission=-114.0, fees=0.0, spread=443.0, a_lots=38.0, a_gross=1540.2, a_commission=-114.0, a_spread=443.0, symbols={})
        kept = {"left": 0, "logins_lots": {"a": {"7": 30.4}, "b": {"7": 7.6}}}
        with mock.patch.object(views_staff, "_kept_slippage", return_value=kept):
            self.assertTrue(views_staff._apply_bridge_split(rows, (None, None)))
        f = rows[0]["period"]
        self.assertEqual((round(f["a_lots"], 4), round(f["a_gross"], 2), round(f["a_commission"], 2), round(f["a_spread"], 2), round(f["a_kept"], 2), round(f["b_kept"], 2)), (30.4, 1232.16, -91.2, 354.4, 8.0, 2.0))
        m = views_staff._book_money(rows, [{"book": "mixed", "login": 7, "profit": 0.0}], False)
        self.assertEqual((m["a"]["lots"], m["b"]["lots"], m["a"]["gross"], m["b"]["gross"], m["kept"], m["kept_b"], m["kept_total"]), (30.4, 7.6, 1232.16, 308.04, 8.0, 2.0, 10.0))
        self.assertEqual(round(m["a"]["net"] + m["b"]["net"], 2), round(1540.2 - 114.0, 2))              # A + B is exactly the account

    def test_until_the_bridge_is_read_a_mixed_account_stays_split_by_mt5(self):
        from clients import views_staff
        rows = [self.row("mixed", 10.0, 7)]
        with mock.patch.object(views_staff, "_kept_slippage", return_value={"left": 3, "logins_lots": {"a": {}, "b": {}}}):
            self.assertFalse(views_staff._apply_bridge_split(rows, (None, None)))
        self.assertEqual(rows[0]["period"]["a_lots"], 1.0)
        self.assertIsNone(views_staff._apply_bridge_split([self.row("A", 1.0, 1)], (None, None)))
