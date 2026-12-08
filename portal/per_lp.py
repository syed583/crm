"""The tally broken down by liquidity provider and symbol: lots sent against lots in the provider's account, its
profit, and what clients hold open there against what the provider's account holds."""

from __future__ import annotations

from collections import defaultdict


def where_to(deal, found: dict | None) -> dict:
    """Where a deal's lots went, as fractions: {bridge LP name: part} or {("gateway", name): 1}. Empty = kept."""
    route = found.get(deal.ticket) if found else None
    if route and route["a"] + route["b"] > 0:
        return {name: lots / (route["a"] + route["b"]) for name, lots in route["lps"].items()}
    return {("gateway", deal.gateway or "ticket only"): 1.0} if deal.hedged else {}


def build(*, sent, by_gateway, gateway_account, bridge_account, statements, lp_open, client_open, coverage, accounts) -> list[dict]:
    """sent / client_open are keyed by (where, symbol); lp_open and coverage by (account, symbol).
    accounts names the MT5 coverage accounts, which are connected even on days they did not trade."""

    def group_of(where, symbol):
        if isinstance(where, tuple):
            return gateway_account.get((where[1], symbol)) or f"Gateway {where[1]} (no LP account found)"
        return bridge_account.get(where) or where

    cells = defaultdict(lambda: defaultdict(lambda: {"sent": 0.0, "there": None, "result": None, "clients": 0.0, "holds": 0.0}))
    for (name, symbol), lots in sent.items():
        cells[group_of(name, symbol)][symbol]["sent"] += lots
    for (gateway, symbol), lots in by_gateway.items():
        cells[group_of(("gateway", gateway), symbol)][symbol]["sent"] += lots
    connected = set(accounts)
    for (account, symbol), (lots, result) in coverage.items():
        c = cells[account][symbol]
        c["there"] = (c["there"] or 0.0) + lots
        c["result"] = (c["result"] or 0.0) + result
    for st in statements:
        connected.add(st.lp_name)
        for symbol, (lots, result) in st.by_symbol.items():
            c = cells[st.lp_name][symbol]
            c["there"] = (c["there"] or 0.0) + lots
            c["result"] = (c["result"] or 0.0) + result
    for (account, symbol), lots in lp_open.items():
        connected.add(account)
        cells[account][symbol]["holds"] += lots
    for (where, symbol), lots in client_open.items():
        cells[group_of(where, symbol)][symbol]["clients"] += lots

    known_as = {account: name for name, account in bridge_account.items() if account}
    out = []
    for group, symbols in cells.items():
        rows = []
        for symbol, c in symbols.items():
            there = c["there"] if c["there"] is not None else (0.0 if group in connected else None)
            rows.append({"symbol": symbol, "sent": c["sent"], "there": there, "difference": None if there is None else c["sent"] - there,
                         "result": c["result"], "clients": c["clients"], "holds": c["holds"] if group in connected else None,
                         "uncovered": c["clients"] - c["holds"] if group in connected else c["clients"]})
        rows = [r for r in rows if r["sent"] or r["there"] or abs(r["clients"]) >= 0.005 or abs(r["holds"] or 0) >= 0.005]
        if not rows:
            continue
        rows.sort(key=lambda r: (-max(r["sent"], r["there"] or 0), r["symbol"]))
        out.append({"name": group, "bridge_name": known_as.get(group, ""), "connected": group in connected, "rows": rows,
                    "sent": sum(r["sent"] for r in rows), "there": sum(r["there"] or 0 for r in rows) if group in connected else None,
                    "result": sum(r["result"] or 0 for r in rows) if group in connected else None,
                    "gaps": sum(1 for r in rows if abs(r["uncovered"]) >= 0.005)})
    return sorted(out, key=lambda g: (-max(g["sent"], g["there"] or 0), g["name"]))
