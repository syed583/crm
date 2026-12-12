"""Spread, slippage and the money formula, and the check that decides whether the money is shown."""

from django.test import SimpleTestCase

from mt5.manager_service import DealInfo
from mt5.tradecosts import aggregate, costs_of, formula_check


def deal(n, action, price, *, entry=0, bid=1.10000, ask=1.10020, gateway=0.0, lots=2.0, profit=0.0, open_price=0.0, login=1, symbol="EURUSD", ticks=True,
         contract=0.0, rate=0.0):
    return DealInfo(contract_size=contract, rate_profit=rate, ticket=n, time=1_700_000_000 + n, action=action, entry=entry, symbol=symbol, volume_lots=lots, price=price, profit=profit, swap=0.0,
                    commission=0.0, comment="", login=login, market_bid=bid, market_ask=ask, price_gateway=gateway, digits=5,
                    tick_size=0.00001 if ticks else 0.0, tick_value=1.0 if ticks else 0.0, price_position=open_price)


class TradeCostMathTests(SimpleTestCase):
    def test_points_and_money_of_one_buy(self):
        c = costs_of(deal(1, 0, 1.10025, gateway=1.10010))
        self.assertAlmostEqual(c["spread_pts"], 20.0, places=6)           # ask - bid = 0.00020 = 20 points
        self.assertAlmostEqual(c["slip_pts"], 5.0, places=6)              # paid 5 points above the ask
        self.assertAlmostEqual(c["lp_pts"], 15.0, places=6)               # the LP gave 1.10010: the broker kept 15 points
        self.assertAlmostEqual(c["spread_usd"], 20.0, places=4)           # half the spread = 10 ticks x $1 x 2 lots
        self.assertAlmostEqual(c["slip_usd"], 10.0, places=4)             # 5 ticks x $1 x 2 lots
        self.assertAlmostEqual(c["lp_usd"], 30.0, places=4)               # 15 ticks x $1 x 2 lots

    def test_a_sell_is_measured_against_the_bid(self):
        c = costs_of(deal(2, 1, 1.09990, gateway=1.10000))
        self.assertAlmostEqual(c["slip_pts"], 10.0, places=6)             # sold 10 points below the bid: worse for the client
        self.assertAlmostEqual(c["lp_pts"], 10.0, places=6)               # the LP paid 1.10000, the client got 1.09990

    def test_no_quote_no_numbers_and_no_tick_data_no_money(self):
        self.assertIsNone(costs_of(deal(3, 0, 1.1, bid=0.0, ask=0.0)))
        c = costs_of(deal(4, 0, 1.10025, ticks=False))
        self.assertAlmostEqual(c["slip_pts"], 5.0, places=6)              # points need only the prices
        self.assertIsNone(c["slip_usd"])                                  # money needs the tick data
        self.assertIsNone(costs_of(deal(5, 2, 1.1)))                      # a balance entry is not a trade

    def test_the_formula_check_compares_with_the_profit_mt5_booked(self):
        # a long closed by a sell: price moved +0.00100 = 100 ticks x $1 x 2 lots = $200
        self.assertTrue(formula_check(deal(6, 1, 1.10100, entry=1, open_price=1.10000, profit=200.0)))
        self.assertFalse(formula_check(deal(7, 1, 1.10100, entry=1, open_price=1.10000, profit=57.0)))
        # a short closed by a buy: price moved down 0.00100 = $200 of profit
        self.assertTrue(formula_check(deal(8, 0, 1.09900, entry=1, open_price=1.10000, profit=200.0)))
        self.assertIsNone(formula_check(deal(9, 1, 1.10100, entry=0, open_price=0.0)))      # an opening deal cannot be tested

    def test_the_money_is_trusted_only_when_the_formula_matches_enough_closed_trades(self):
        good = [deal(10 + i, 1, 1.10100, entry=1, open_price=1.10000, profit=200.0) for i in range(9)] + [deal(30, 1, 1.10100, entry=1, open_price=1.10000, profit=1.0)]
        data = aggregate(good, {1})
        self.assertEqual((data["check"]["tested"], data["check"]["agreed"]), (10, 9))
        self.assertTrue(data["money_trusted"])                              # 90% agree: enough
        bad = [deal(40 + i, 1, 1.10100, entry=1, open_price=1.10000, profit=50.0) for i in range(10)]
        self.assertFalse(aggregate(bad, {1})["money_trusted"])
        self.assertFalse(aggregate([deal(60, 0, 1.1, ticks=False)], {1})["money_trusted"])      # nothing could be tested

    def test_aggregate_per_symbol_with_median_and_worst_fills(self):
        deals = [deal(70, 0, 1.10020), deal(71, 0, 1.10020), deal(72, 0, 1.10520),                  # slippage 0, 0, 500 points
                 deal(73, 0, 1.10025, login=2)]                                                      # another account: left out
        data = aggregate(deals, {1})
        eur = data["symbols"][0]
        self.assertEqual((eur["symbol"], eur["trades"], eur["quoted"]), ("EURUSD", 3, 3))
        self.assertAlmostEqual(eur["slip_pts"], 500 / 3, places=4)         # the average is pulled up by one large fill
        self.assertEqual(eur["median_slip_pts"], 0.0)                       # the median shows it is one trade
        self.assertAlmostEqual(eur["worse_pct"], 100 / 3, places=4)
        self.assertEqual([w["ticket"] for w in data["worst"]], [72])
        self.assertAlmostEqual(data["worst"][0]["slip_usd"], 1000.0, places=3)      # 500 ticks x $1 x 2 lots


class PerBookTests(SimpleTestCase):
    def test_each_book_adds_up_what_mt5_booked_and_the_broker_result_is_the_opposite(self):
        def booked(n, login, action, entry, profit, swap=0.0, commission=0.0, fee=0.0, gateway=0.0, price=1.10025):
            d = deal(n, action, price, entry=entry, login=login, profit=profit, gateway=gateway)
            d.swap, d.commission, d.fee = swap, commission, fee
            return d
        deals = [booked(1, 10, 0, 0, 0.0, commission=-3.0), booked(2, 10, 1, 1, -120.0, swap=-1.5, commission=-3.0, fee=-0.5),     # B-book client loses
                 booked(3, 20, 0, 0, 0.0, commission=-2.0, gateway=1.10010), booked(4, 20, 1, 1, 40.0, commission=-2.0),          # A-book client wins
                 booked(5, 30, 2, 0, 500.0)]                                                                                      # a deposit: not a trade
        data = aggregate(deals, {10, 20, 30}, book_of={10: "B", 20: "A", 30: "mixed"})
        per = {b["book"]: b for b in data["books"]}
        b = per["B"]
        self.assertEqual((b["deals"], b["closing"], b["gross"], b["swap"], b["commission"], b["fees"]), (2, 1, -120.0, -1.5, -6.0, -0.5))
        self.assertEqual(b["net"], -128.0)                                # the clients' closed result; the broker holds the other side: +128
        a = per["A"]
        self.assertEqual((a["deals"], a["closing"], a["gross"], a["commission"], a["net"]), (2, 1, 40.0, -4.0, 36.0))
        self.assertEqual(a["hedged"], 1)
        self.assertAlmostEqual(a["lp_usd"], 30.0, places=4)               # the one hedged deal: 15 ticks x $1 x 2 lots
        self.assertEqual(per["mixed"]["deals"], 0)                        # the deposit is not a buy or sell
        self.assertEqual([x["book"] for x in data["books"]], ["A", "B", "mixed", "unset", "demo"])
        self.assertEqual(aggregate(deals, {10})["books"], [])             # without a book map there is no per-book list


class PerGroupTests(SimpleTestCase):
    def test_each_group_adds_up_what_mt5_booked(self):
        def booked(n, login, action, entry, profit, commission=0.0):
            d = deal(n, action, 1.10025, entry=entry, login=login, profit=profit)
            d.commission = commission
            return d
        deals = [booked(1, 10, 0, 0, 0.0, -3.0), booked(2, 10, 1, 1, -120.0, -3.0), booked(3, 11, 1, 1, 15.0, -1.0), booked(4, 20, 1, 1, 40.0, -2.0)]
        data = aggregate(deals, {10, 11, 20}, group_of={10: r"real\B\GroupX", 11: r"real\B\GroupX", 20: r"real\A\GroupY"})
        per = {g["group"]: g for g in data["groups"]}
        x = per[r"real\B\GroupX"]
        self.assertEqual((x["deals"], x["closing"], x["gross"], x["commission"], x["net"]), (3, 2, -105.0, -7.0, -112.0))
        self.assertEqual(per[r"real\A\GroupY"]["net"], 38.0)
        self.assertEqual([g["group"] for g in data["groups"]], [r"real\B\GroupX", r"real\A\GroupY"])        # the busiest group first
        self.assertEqual(aggregate(deals, {10})["groups"], [])



class ContractSizeMoneyTests(SimpleTestCase):
    """Forex style symbols: MT5 leaves the tick value empty, but the contract size and the profit-currency rate are on the deal."""

    def test_money_from_the_contract_size_matches_the_tick_method(self):
        c = costs_of(deal(1, 0, 1.10025, gateway=1.10010, ticks=False, contract=100000.0, rate=1.0))
        self.assertAlmostEqual(c["spread_usd"], 20.0, places=4)           # 0.0001 x 2 lots x 100,000
        self.assertAlmostEqual(c["slip_usd"], 10.0, places=4)
        self.assertAlmostEqual(c["lp_usd"], 30.0, places=4)

    def test_the_profit_currency_rate_is_applied(self):
        c = costs_of(deal(2, 0, 1.10025, ticks=False, contract=100000.0, rate=0.5))     # profit in a currency worth half a dollar
        self.assertAlmostEqual(c["slip_usd"], 5.0, places=4)

    def test_the_formula_check_works_with_the_contract_size_too(self):
        self.assertTrue(formula_check(deal(3, 1, 1.10100, entry=1, open_price=1.10000, profit=200.0, ticks=False, contract=100000.0, rate=1.0)))
        self.assertFalse(formula_check(deal(4, 1, 1.10100, entry=1, open_price=1.10000, profit=90.0, ticks=False, contract=100000.0, rate=1.0)))

    def test_a_symbol_with_neither_has_points_but_no_dollars_and_a_dash_not_a_zero(self):
        deals = [deal(10, 0, 1.10025, symbol="EURUSD", ticks=False, contract=100000.0, rate=1.0),
                 deal(11, 0, 1.10520, symbol="BTCUSD", ticks=False), deal(12, 0, 1.10020, symbol="BTCUSD", ticks=False)]       # BTC: no money data
        data = aggregate(deals, {1})
        per = {x["symbol"]: x for x in data["symbols"]}
        self.assertAlmostEqual(per["EURUSD"]["spread_usd"], 20.0, places=4)
        self.assertIsNone(per["BTCUSD"]["spread_usd"])                      # not 0: there is simply no figure
        self.assertIsNone(per["BTCUSD"]["slip_usd"])
        self.assertAlmostEqual(per["BTCUSD"]["slip_pts"], 250.0, places=4)  # the points are exact: (500 + 0) / 2
        self.assertEqual(data["money_trades"], 1)
        self.assertEqual(data["no_money_symbols"], ["BTCUSD"])
        self.assertAlmostEqual(data["totals"]["spread_usd"], 20.0, places=4)   # the total covers only what has money
        self.assertEqual([w["ticket"] for w in data["worst_no_money"]], [11])  # the big BTC fill is still listed, by points
        self.assertEqual([w["ticket"] for w in data["worst"]], [10])            # the forex trade has dollars, so it is in the ordinary list
