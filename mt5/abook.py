"""How much of the trading went to the liquidity provider (A-book), read only, from MT5's own deal records.

MT5 keeps the liquidity provider's price on a deal that the bridge covered. A buy or sell deal carrying that price counts as A-book, the others
as B-book. Spread, slippage and the difference against the LP price are worked out as on the Trade costs page (mt5/tradecosts.py) and shown in
money only when that formula reproduces the profit MT5 booked. Commission and swap are the amounts MT5 booked, added up.
"""

from __future__ import annotations

from mt5.tradecosts import TRUST_AT, costs_of, formula_check


def _blank() -> dict:
    return {"deals": 0, "lots": 0.0, "gross": 0.0, "commission": 0.0, "swap": 0.0, "spread": 0.0, "slip": 0.0, "kept": 0.0}


def split(deals, logins) -> dict:
    """A-book and B-book figures of these accounts' buy and sell deals, in total and per symbol."""
    total = {"A": _blank(), "B": _blank()}
    per: dict[str, dict] = {}
    tested = agreed = 0
    for d in deals:
        if d.login not in logins or d.action not in (0, 1):
            continue
        ok = formula_check(d)
        if ok is not None:
            tested += 1
            agreed += 1 if ok else 0
        side = "A" if d.price_gateway > 0 else "B"
        costs = costs_of(d)
        symbol = per.setdefault(d.symbol, {"A": _blank(), "B": _blank()})
        for row in (total[side], symbol[side]):
            row["deals"] += 1
            row["lots"] += d.volume_lots
            row["gross"] += d.profit
            row["commission"] += d.commission + d.fee
            row["swap"] += d.swap
            if costs and costs["spread_usd"] is not None:
                row["spread"] += costs["spread_usd"]
                row["slip"] += costs["slip_usd"]
                row["kept"] += costs["lp_usd"] or 0.0

    def share(a, b):
        return 100.0 * a["lots"] / (a["lots"] + b["lots"]) if a["lots"] + b["lots"] else 0.0

    symbols = [{"symbol": name, "a": s["A"], "b": s["B"], "lots": s["A"]["lots"] + s["B"]["lots"], "a_pct": share(s["A"], s["B"])} for name, s in per.items()]
    symbols.sort(key=lambda s: -s["lots"])
    a, b = total["A"], total["B"]
    return {"a": a, "b": b, "lots": a["lots"] + b["lots"], "a_pct": share(a, b), "b_pct": 100.0 - share(a, b) if a["lots"] + b["lots"] else 0.0,
            "symbols": symbols, "money_trusted": bool(tested) and agreed / tested >= TRUST_AT}
