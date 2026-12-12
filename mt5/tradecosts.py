"""The spread and the slippage MT5 recorded on each trade, in points and in money, read only.

Every deal carries the market bid and ask on the server at the moment it was executed, and for a hedged (A-book) deal the price the
liquidity provider gave. From that, for each buy or sell deal:

    spread paid     half of (ask - bid): the client pays half the spread on each side of a trade, so open plus close is the whole spread
    slippage        executed price against the market quote at that moment (buy: price - ask, sell: bid - price); positive = worse for the client
    kept vs LP      executed price against the liquidity provider's price (buy: price - LP price, sell: LP price - price); positive = the broker kept it

In points (the symbol's last price digit) these need only the prices. In money they are price differences / tick size x tick value x lots.
Money is only shown after it has been checked: on every deal that closes a position the same formula is applied to the price moved since
the open and compared with the profit MT5 booked. If it does not reproduce that profit on enough deals, the money is not trusted and not shown.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import median

TRUST_AT = 0.90            # share of closing deals whose profit the formula must reproduce before the money figures are shown


def _money(price_diff: float, deal) -> float | None:
    """A price difference on this deal in the account's currency. Two ways, whichever MT5 gave the data for: tick size and tick value (futures
    style symbols), or contract size and the profit-currency rate (forex style symbols, where MT5 leaves the tick value empty)."""
    if deal.volume_lots <= 0:
        return None
    if deal.tick_size > 0 and deal.tick_value > 0:
        return price_diff / deal.tick_size * deal.tick_value * deal.volume_lots
    if deal.contract_size > 0 and deal.rate_profit > 0:
        return price_diff * deal.volume_lots * deal.contract_size * deal.rate_profit
    return None


def has_money(deal) -> bool:
    return _money(1.0, deal) is not None


def costs_of(deal) -> dict | None:
    """Spread, slippage and LP difference of one buy or sell deal, in points and (when MT5 gave the tick data) in money; None without a quote."""
    if deal.action not in (0, 1) or deal.market_bid <= 0 or deal.market_ask <= 0 or deal.digits <= 0 or deal.price <= 0:
        return None
    point, buy = 10.0 ** -deal.digits, deal.action == 0
    half = (deal.market_ask - deal.market_bid) / 2
    slip = (deal.price - deal.market_ask) if buy else (deal.market_bid - deal.price)
    lp = None if deal.price_gateway <= 0 else ((deal.price - deal.price_gateway) if buy else (deal.price_gateway - deal.price))
    out = {"spread_pts": (deal.market_ask - deal.market_bid) / point, "slip_pts": slip / point, "lp_pts": None if lp is None else lp / point,
           "spread_usd": None, "slip_usd": None, "lp_usd": None}
    if has_money(deal):
        out["spread_usd"], out["slip_usd"] = _money(half, deal), _money(slip, deal)
        out["lp_usd"] = None if lp is None else _money(lp, deal)
    return out


def formula_check(deal) -> bool | None:
    """Does price-moved / tick size x tick value x lots reproduce the profit MT5 booked on this closing deal? None when it cannot be tested."""
    if deal.action not in (0, 1) or deal.entry not in (1, 2, 3) or deal.price_position <= 0 or not has_money(deal):
        return None
    moved = (deal.price - deal.price_position) if deal.action == 1 else (deal.price_position - deal.price)   # a sell closes a long, a buy a short
    expected = _money(moved, deal)
    return abs(expected - deal.profit) <= max(0.05, 0.01 * abs(deal.profit))


BOOK_LABELS = (("A", "A-book"), ("B", "B-book"), ("mixed", "Mixed A/B"), ("unset", "Book not set"), ("demo", "Demo (practice money)"))


def aggregate(deals, logins, *, worst: int = 10, book_of: dict | None = None, group_of: dict | None = None) -> dict:
    """Per symbol and in total, for the buy and sell deals of these accounts. book_of ({login: "A" / "B" / "mixed" / "unset"}) also gives, per
    book, the amounts MT5 itself booked on those deals (trade profit, swap, commission, fees): exact sums of the deals, nothing estimated."""
    per_book = defaultdict(lambda: {"deals": 0, "closing": 0, "gross": 0.0, "swap": 0.0, "commission": 0.0, "fees": 0.0, "hedged": 0, "lp_usd": 0.0})
    per_group = defaultdict(lambda: {"deals": 0, "closing": 0, "gross": 0.0, "swap": 0.0, "commission": 0.0, "fees": 0.0, "hedged": 0, "lp_usd": 0.0})
    per = defaultdict(lambda: {"trades": 0, "quoted": 0, "spread_pts": 0.0, "slip_pts": 0.0, "slips": [], "worse": 0, "hedged": 0, "lp_pts": 0.0,
                               "spread_usd": 0.0, "slip_usd": 0.0, "lp_usd": 0.0, "money_trades": 0, "lp_money_trades": 0})
    check = {"tested": 0, "agreed": 0}
    trades = quoted = 0
    worst_list, worst_nomoney = [], []
    for d in deals:
        if d.login not in logins or d.action not in (0, 1):
            continue
        trades += 1
        row = per[d.symbol]
        row["trades"] += 1
        for table, key in ((per_book, book_of.get(d.login, "unset") if book_of is not None else None),
                           (per_group, group_of.get(d.login, "") if group_of is not None else None)):
            if key is None:                                        # what MT5 booked on this deal: exact amounts, added up as they are
                continue
            b = table[key]
            b["deals"] += 1
            b["closing"] += 1 if d.entry in (1, 2, 3) else 0
            b["gross"] += d.profit
            b["swap"] += d.swap
            b["commission"] += d.commission
            b["fees"] += d.fee
        ok = formula_check(d)
        if ok is not None:
            check["tested"] += 1
            check["agreed"] += 1 if ok else 0
        c = costs_of(d)
        if c is None:
            continue
        quoted += 1
        row["quoted"] += 1
        row["spread_pts"] += c["spread_pts"]
        row["slip_pts"] += c["slip_pts"]
        row["slips"].append(c["slip_pts"])
        row["worse"] += 1 if c["slip_pts"] > 0 else 0
        if c["lp_pts"] is not None:
            row["hedged"] += 1
            row["lp_pts"] += c["lp_pts"]
            for table, key in ((per_book, book_of.get(d.login, "unset") if book_of is not None else None),
                               (per_group, group_of.get(d.login, "") if group_of is not None else None)):
                if key is not None:
                    table[key]["hedged"] += 1
                    table[key]["lp_usd"] += c["lp_usd"] or 0.0
        if c["spread_usd"] is not None:                            # money only where MT5 gave what it takes; the rest stays "no money", never 0
            row["money_trades"] += 1
            row["spread_usd"] += c["spread_usd"]
            row["slip_usd"] += c["slip_usd"]
            if c["lp_usd"] is not None:
                row["lp_money_trades"] += 1
                row["lp_usd"] += c["lp_usd"]
            if c["slip_usd"] > 0:
                worst_list.append((c["slip_usd"], d, c))
        elif c["slip_pts"] > 0:
            worst_nomoney.append((c["slip_pts"], d, c))
    symbols = []
    for symbol, r in per.items():
        q, h = r["quoted"], r["hedged"]
        symbols.append({"symbol": symbol, "trades": r["trades"], "quoted": q, "spread_pts": r["spread_pts"] / q if q else 0.0,
                        "slip_pts": r["slip_pts"] / q if q else 0.0, "median_slip_pts": median(r["slips"]) if r["slips"] else 0.0,
                        "worse_pct": 100.0 * r["worse"] / q if q else 0.0, "hedged": h, "lp_pts": r["lp_pts"] / h if h else 0.0,
                        "money_trades": r["money_trades"],
                        "spread_usd": r["spread_usd"] if r["money_trades"] else None, "slip_usd": r["slip_usd"] if r["money_trades"] else None,
                        "lp_usd": r["lp_usd"] if r["lp_money_trades"] else None})
    symbols.sort(key=lambda s: -s["trades"])
    worst_list.sort(key=lambda x: -x[0])
    worst_nomoney.sort(key=lambda x: -x[0])
    ratio = check["agreed"] / check["tested"] if check["tested"] else None
    books = []
    for key, label in BOOK_LABELS:
        b = per_book[key]
        net = b["gross"] + b["swap"] + b["commission"] + b["fees"]
        books.append({"book": key, "label": label, **b, "net": net})
    groups = [{"group": g, **b, "net": b["gross"] + b["swap"] + b["commission"] + b["fees"]} for g, b in per_group.items()] if group_of is not None else []
    groups.sort(key=lambda g: -g["deals"])
    return {"trades": trades, "quoted": quoted, "symbols": symbols, "books": books if book_of is not None else [], "groups": groups, "check": {**check, "ratio": ratio},
            "money_trusted": ratio is not None and ratio >= TRUST_AT,
            "totals": {k: sum(s[k] or 0.0 for s in symbols) for k in ("spread_usd", "slip_usd", "lp_usd")},
            "money_trades": sum(s["money_trades"] for s in symbols),
            "no_money_symbols": [s["symbol"] for s in symbols if s["quoted"] and not s["money_trades"]],
            "worst_no_money": [{"ticket": d.ticket, "login": d.login, "symbol": d.symbol, "side": "buy" if d.action == 0 else "sell", "lots": d.volume_lots,
                                "price": d.price, "bid": d.market_bid, "ask": d.market_ask, "slip_pts": c["slip_pts"], "time": d.time}
                               for pts, d, c in worst_nomoney[:worst]],
            "worst": [{"ticket": d.ticket, "login": d.login, "symbol": d.symbol, "side": "buy" if d.action == 0 else "sell", "lots": d.volume_lots,
                       "price": d.price, "bid": d.market_bid, "ask": d.market_ask, "slip_pts": c["slip_pts"], "slip_usd": usd, "time": d.time}
                      for usd, d, c in worst_list[:worst]]}
