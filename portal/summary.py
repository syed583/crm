"""Per-symbol summary laid out like the MT5 Manager terminal's Summary tab, so the two can be compared row by row.

Built from every open position on the server (one masked request), which matches the server's own Summary totals.
Each row: symbol, client positions, buy / sell / net lots, profit, swap, profit full (profit + swap), and the groups involved.
"""

from __future__ import annotations

from collections import defaultdict

from django.shortcuts import render

from core.decorators import money_role_required
from mt5.manager_service import ManagerServiceError, get_manager_service


@money_role_required
def summary(request):
    ctx = {"rows": [], "error": "", "totals": {}, "accounts": 0}
    try:
        with get_manager_service() as svc:
            positions = svc.positions_in_group("*")
            login_group = {u.login: u.group for u in svc.users_in_group("*")}
    except ManagerServiceError as exc:
        ctx["error"] = str(exc)
        positions, login_group = [], {}
    per = defaultdict(lambda: {"positions": 0, "buy": 0.0, "sell": 0.0, "profit": 0.0, "swap": 0.0, "logins": set(), "groups": defaultdict(float)})
    for p in positions:
        s = per[p.symbol]
        s["positions"] += 1
        s["buy" if p.side == "buy" else "sell"] += p.volume_lots
        s["profit"] += p.profit
        s["swap"] += p.swap
        s["logins"].add(p.login)
        s["groups"][login_group.get(p.login, "?")] += p.profit
    rows = []
    for sym, s in per.items():
        rows.append({"symbol": sym, "positions": s["positions"], "buy": round(s["buy"], 2), "sell": round(s["sell"], 2), "net": round(s["buy"] - s["sell"], 2),
                     "profit": round(s["profit"], 2), "swap": round(s["swap"], 2), "full": round(s["profit"] + s["swap"], 2), "accounts": len(s["logins"]),
                     "groups": sorted(((g, round(v, 2)) for g, v in s["groups"].items()), key=lambda x: -abs(x[1]))})
    rows.sort(key=lambda r: -abs(r["profit"]))
    ctx["rows"] = rows
    pos_rows = [{"login": p.login, "group": login_group.get(p.login, "?"), "ticket": p.ticket, "symbol": p.symbol, "side": p.side,
                 "lots": round(p.volume_lots, 2), "profit": round(p.profit, 2), "swap": round(p.swap, 2)} for p in positions]
    ctx["pos_rows"] = sorted(pos_rows, key=lambda r: -abs(r["profit"]))
    by_group = defaultdict(lambda: {"positions": 0, "profit": 0.0, "logins": set(), "symbols": set()})
    for r in pos_rows:
        g = by_group[r["group"]]
        g["positions"] += 1
        g["profit"] += r["profit"]
        g["logins"].add(r["login"])
        g["symbols"].add(r["symbol"])
    ctx["groups"] = sorted(({"group": k, "positions": v["positions"], "profit": round(v["profit"], 2), "accounts": len(v["logins"]),
                             "symbols": ", ".join(sorted(v["symbols"]))} for k, v in by_group.items()), key=lambda r: -abs(r["profit"]))
    ctx["totals"] = {k: round(sum(r[k] for r in rows), 2) for k in ("positions", "buy", "sell", "net", "profit", "swap", "full")}
    ctx["accounts"] = len({p.login for p in positions})
    return render(request, "portal/summary.html", ctx)
