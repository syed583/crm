"""The balance walk and its comparison with MT5's reports: pure functions, hand-made figures."""

from datetime import date

from django.test import SimpleTestCase

from mt5 import balance_walk
from mt5.period import blank

D = date(2026, 9, 1)
L = date(2026, 12, 12)


def fig(**more):
    f = blank()
    f.update(more)
    return f


def acct(login, balance, **more):
    return {"login": login, "balance": balance, "registration": None, "group": "real\\A", "book": "A", **more}


class WalkTests(SimpleTestCase):
    def test_an_account_whose_figures_explain_its_balance_adds_up_to_zero(self):
        # opening 1000; +500 deposit; -200 withdrawal; trading +95 (profit 100, swap -2, commission -3); other +4.5 -> 1399.5
        f = fig(deposits=500.0, withdrawals=200.0, gross=100.0, swap=-2.0, commission=-3.0, pl=95.0, other_deals=4.5)
        w = balance_walk.account_walk(acct(1, 1399.5), f, {"balance": 0.0, "credit": 0.0}, {"balance": 399.5, "credit": 0.0}, D, L)
        self.assertEqual((w["open"], w["close"], w["walk"], w["diff"], w["other"]), (1000.0, 1399.5, 1399.5, 0.0, 4.5))

    def test_a_figure_that_does_not_explain_the_balance_is_a_difference_and_not_hidden(self):
        f = fig(deposits=500.0, pl=95.0, gross=100.0, swap=-2.0, commission=-3.0, other_deals=0.0)          # 5.00 of the balance move has no deal behind it
        w = balance_walk.account_walk(acct(1, 1600.0), f, {"balance": 0.0, "credit": 0.0}, {"balance": 600.0, "credit": 0.0}, D, L)
        self.assertEqual((w["plug"], w["other"], w["diff"]), (5.0, 0.0, 5.0))
        self.assertTrue(any("charge/correction/bonus" in why for why in balance_walk.causes(w)))

    def test_credit_is_kept_apart(self):
        f = fig(credit_in=50.0, credit_out=20.0)
        w = balance_walk.account_walk(acct(1, 100.0), f, {"balance": 0.0, "credit": 0.0}, {"balance": 0.0, "credit": 0.0}, D, L)
        self.assertEqual((w["credit_in"], w["credit_out"], w["open"], w["close"], w["diff"]), (50.0, 20.0, 100.0, 100.0, 0.0))

    def test_an_account_opened_after_the_last_day_is_left_out(self):
        from datetime import datetime, timezone
        r = acct(1, 10.0, registration=datetime(2026, 12, 20, tzinfo=timezone.utc))
        out = balance_walk.reconcile([r], {}, {}, {}, D, L)
        self.assertEqual((out["rows"], out["skipped_opened_later"]), ([], 1))

    def reconcile(self, report_open, report_close):
        f = {1: fig(deposits=100.0, pl=10.0, gross=10.0), 2: fig(pl=-5.0, gross=-5.0)}
        return balance_walk.reconcile([acct(1, 210.0), acct(2, 95.0)], f, {}, {1: {"balance": 110.0, "credit": 0.0}, 2: {"balance": -5.0, "credit": 0.0}}, D, L, report_open, report_close)

    def test_it_agrees_with_mt5s_reports_to_the_cent(self):
        out = self.reconcile({1: 100.0, 2: 100.0}, {1: 210.0, 2: 95.0})
        self.assertEqual([c["status"] for c in out["checks"]], ["pass"] * len(out["checks"]))
        self.assertEqual(out["totals"]["diff"], 0.0)
        self.assertEqual(out["totals"]["close"], out["totals"]["walk"])

    def test_a_difference_with_mt5s_report_fails_the_check_and_names_the_account(self):
        out = self.reconcile({1: 100.0, 2: 100.0}, {1: 212.5, 2: 95.0})
        failed = [c for c in out["checks"] if c["status"] == "FAIL"]
        self.assertTrue(failed)
        self.assertEqual({c["difference"] for c in failed}, {-2.5})
        x = {r["login"]: r for r in out["rows"]}[1]
        self.assertEqual((x["diff_close"], x["diff_walk_mt5"]), (-2.5, -2.5))
        self.assertTrue(any("closing balance differs" in why for why in balance_walk.causes(x)))

    def test_an_account_without_a_report_is_said_to_have_none(self):
        out = self.reconcile({1: 100.0}, {1: 210.0})
        x = {r["login"]: r for r in out["rows"]}[2]
        self.assertEqual((x["mt5_open"], x["mt5_close"]), (None, None))
        self.assertTrue(any("no daily report" in why for why in balance_walk.causes(x)))
        self.assertIn("1 of 2 accounts have a report", [c["note"] for c in out["checks"]][3])

    def test_without_any_report_only_the_walk_is_checked(self):
        out = self.reconcile(None, None)
        self.assertEqual(len(out["checks"]), 3)
        self.assertEqual(out["checks"][0]["status"], "pass")


class FiguresTests(SimpleTestCase):
    """The period figures the walk uses: other counted from the deals, fees apart, symbols for the spread memo."""

    def test_period_figures_count_other_deals_fees_and_symbols(self):
        from mt5.manager_service import DealInfo
        from mt5.period import _figures_from

        def d(ticket, action, profit, **more):
            return DealInfo(ticket=ticket, time=100, action=action, entry=1, symbol=more.pop("symbol", ""), volume_lots=more.pop("lots", 0.0), price=1.1, profit=profit,
                            swap=more.pop("swap", 0.0), commission=more.pop("commission", 0.0), comment="", login=1, **more)
        deals = [d(1, 1, 100.0, symbol="EURUSD", lots=1.0, swap=-2.0, commission=-3.0, fee=-1.0, price_gateway=1.1005, market_bid=1.1, market_ask=1.1002, digits=5, contract_size=100000.0, rate_profit=1.0, price_position=1.099),
                 d(2, 4, -7.5), d(3, 5, 2.0), d(4, 6, 10.0), d(5, 2, 500.0, commission=-2.0), d(6, 3, 50.0), d(7, 20, 9.0)]
        f = _figures_from(deals, 1000)[1]
        self.assertEqual((f["other_deals"], f["other_by_action"]), (2.5, {4: -7.5, 5: 2.0, 6: 10.0, 2: -2.0}))       # the credit deals (3, 20) are not balance deals
        self.assertEqual((f["deposits"], f["credit_in"], f["fees"], f["a_fees"], f["commission"]), (500.0, 50.0, -1.0, -1.0, -3.0))
        self.assertEqual(f["symbols"]["EURUSD"]["deals"], 1)
        self.assertEqual(f["symbols"]["EURUSD"]["a_deals"], 1)


class DealLinesTests(SimpleTestCase):
    def deal(self, ticket, t, action, profit, swap=0.0, commission=0.0, fee=0.0):
        from mt5.manager_service import DealInfo
        return DealInfo(ticket=ticket, time=t, action=action, entry=1, symbol="EURUSD" if action < 2 else "", volume_lots=1.0 if action < 2 else 0.0, price=1.1, profit=profit,
                        swap=swap, commission=commission, comment="a comment that must not be printed", fee=fee)

    def test_rounding_of_parts_shows_up_between_the_sums(self):
        deals = [self.deal(1, 100, 1, 0.004, commission=-0.0049), self.deal(2, 110, 1, 0.004, commission=-0.0049), self.deal(3, 120, 1, 0.004, commission=-0.0049),
                 self.deal(4, 130, 3, 50.0), self.deal(5, 999, 1, 1.0)]
        d = balance_walk.deal_lines(deals, 0, 500)
        self.assertEqual((d["money_deals"], len(d["lines"]), len(d["after"])), (3, 4, 1))                   # the credit deal is listed, the late one is apart
        self.assertAlmostEqual(d["raw_total"], 3 * (0.004 - 0.0049), places=9)
        self.assertEqual((d["each_deal_rounded"], d["parts_rounded"]), (0.0, 0.0))
        self.assertTrue(all("comment" not in x for x in d["lines"]))                                          # no comment, no name

    def test_accounts_without_an_end_report_are_listed_most_negative_first(self):
        rows = [{"login": 1, "group": "g", "book": "A", "close": 5.0, "open": 0.0, "diff": 0.0, "mt5_close": None},
                {"login": 2, "group": "g", "book": "B", "close": -9.5, "open": 0.0, "diff": 0.0, "mt5_close": None},
                {"login": 3, "group": "g", "book": "B", "close": 1.0, "open": 0.0, "diff": 0.0, "mt5_close": 1.0}]
        self.assertEqual([x["login"] for x in balance_walk.without_end_report(rows)], [2, 1])


class CommissionToTheCentTests(SimpleTestCase):
    """MT5 books each deal's commission to the cent; account 103560 of the live server showed it: 8 deals of -0.075 and one of -0.025."""

    def deal(self, ticket, commission, action=1, t=100):
        from mt5.manager_service import DealInfo
        return DealInfo(ticket=ticket, time=t, action=action, entry=1, symbol="XAUUSD", volume_lots=0.03, price=1.0, profit=0.0, swap=0.0, commission=commission, comment="", login=103560)

    def test_cents_goes_to_the_cent_and_a_half_cent_goes_toward_zero(self):
        from mt5.period import cents
        self.assertEqual([cents(x) for x in (-0.075, -0.025, 0.075, 0.025, -0.076, -2.5, 0.0, -0.001)], [-0.07, -0.02, 0.07, 0.02, -0.08, -2.5, 0.0, 0.0])
        self.assertEqual(repr(cents(-0.0001)), "0.0")                                           # no "-0.0"

    def test_the_commission_of_each_deal_is_booked_to_the_cent_in_the_figures_and_in_the_balance_change(self):
        from mt5.period import _changes_from, _figures_from
        deals = [self.deal(i, -0.075) for i in range(1, 9)] + [self.deal(9, -0.025)]
        f = _figures_from(deals, 1000)[103560]
        self.assertEqual((f["commission"], f["pl"]), (-0.58, -0.58))                           # exact: -0.625
        self.assertEqual(_changes_from(deals, 1000)[103560]["balance"], -0.58)                  # the opening balance is made from the same figure
        self.assertEqual(f["a_commission"], 0.0)

    def test_the_walk_of_that_account_adds_up(self):
        acct = {"login": 103560, "balance": 2.27, "registration": None, "group": "real\\B\\std_Hedge", "book": "B"}
        f = fig(deposits=1601.0, withdrawals=101.0, gross=-1470.01, swap=-27.14, commission=-0.58, pl=-1497.73, other_deals=0.0)
        w = balance_walk.account_walk(acct, f, {"balance": 0.0, "credit": 0.0}, {"balance": 2.27, "credit": 0.0}, D, L)
        self.assertEqual((w["walk"], w["close"], w["diff"]), (2.27, 2.27, 0.0))                  # it was 2.23 with the exact commission: 0.04 off

    def test_the_deal_listing_shows_both_ways_of_adding_the_commission(self):
        deals = [self.deal(i, -0.075) for i in range(1, 9)] + [self.deal(9, -0.025)]
        d = balance_walk.deal_lines(deals, 0, 500)
        self.assertEqual((d["raw_total"], d["as_mt5_books"]), (-0.625, -0.58))
