"""Per-symbol summary laid out like the MT5 Manager terminal's Summary tab, so the two can be compared row by row.

Built from every open position on the server (one masked request), which matches the server's own Summary totals.
Each row: symbol, client positions, buy / sell / net lots, profit, swap, profit full (profit + swap), and the groups involved.
"""

from __future__ import annotations

from collections import defaultdict

from django.shortcuts import render

from core.decorators import money_role_required
from mt5.manager_service import ManagerServiceError, get_manager_service

from . import bridge

BS = chr(92)


@money_role_required
def summary(request):
    ctx = {"rows": [], "error": "", "totals": {}, "accounts": 0}
    import time as _time
    hedged_by_ticket: dict[int, str] = {}   # position ticket -> gateway name of its opening deal ("" = executed in-house)
    try:
        with get_manager_service() as svc:
            positions = svc.positions_in_group("*")
            login_group = {u.login: u.group for u in svc.users_in_group("*")}
            # routing check: was each open position's opening deal sent to a gateway (LP)?
            now = int(_time.time())
            by_login = defaultdict(list)
            for p in positions:
                by_login[p.login].append(p)
            server_now = svc.server_time()
            oldest = max(min([p.opened_at for p in positions if p.opened_at] + [server_now]), server_now - 93 * 86400)
            found, ctx["bridge_error"] = bridge.load(server_now, oldest)
            for login, plist in by_login.items():
                frm = min((p.opened_at for p in plist if p.opened_at), default=now - 30 * 86400) - 86400
                mine = svc.deals(login, frm, now + 86400)
                if found is not None:
                    bridge.apply(mine, found)
                for d in mine:
                    if d.entry == 0 and d.position_id:
                        hedged_by_ticket[d.position_id] = d.gateway or d.external_id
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
    # routing-based books: A = opening deal went to a gateway / LP, B = executed by the server, unknown = opening deal not found
    routing = {"A": {"positions": 0, "profit": 0.0, "lots": 0.0}, "B": {"positions": 0, "profit": 0.0, "lots": 0.0}, "unknown": {"positions": 0, "profit": 0.0, "lots": 0.0}}
    pos_rows = []
    for p in positions:
        if p.ticket in hedged_by_ticket:
            code = "A" if hedged_by_ticket[p.ticket] else "B"
        else:
            code = "unknown"
        routing[code]["positions"] += 1; routing[code]["profit"] += p.profit; routing[code]["lots"] += p.volume_lots
        pos_rows.append({"login": p.login, "group": login_group.get(p.login, "?"), "ticket": p.ticket, "symbol": p.symbol, "side": p.side,
                         "lots": round(p.volume_lots, 2), "profit": round(p.profit, 2), "swap": round(p.swap, 2), "book": code,
                         "gateway": hedged_by_ticket.get(p.ticket, "")})
    for v in routing.values():
        v["profit"] = round(v["profit"], 2); v["lots"] = round(v["lots"], 2)
    ctx["routing"] = routing
    ctx["pos_rows"] = sorted(pos_rows, key=lambda r: -abs(r["profit"]))
    by_group = defaultdict(lambda: {"positions": 0, "profit": 0.0, "logins": set(), "symbols": set(), "a": 0.0, "b": 0.0})
    for r in pos_rows:
        g = by_group[r["group"]]
        g["positions"] += 1; g["profit"] += r["profit"]; g["logins"].add(r["login"]); g["symbols"].add(r["symbol"])
        if r["book"] == "A":
            g["a"] += r["profit"]
        elif r["book"] == "B":
            g["b"] += r["profit"]
    ctx["groups"] = sorted(({"group": k, "positions": v["positions"], "profit": round(v["profit"], 2), "accounts": len(v["logins"]),
                             "a": round(v["a"], 2), "b": round(v["b"], 2), "symbols": ", ".join(sorted(v["symbols"]))} for k, v in by_group.items()),
                           key=lambda r: -abs(r["profit"]))
    ctx["totals"] = {k: round(sum(r[k] for r in rows), 2) for k in ("positions", "buy", "sell", "net", "profit", "swap", "full")}
    ctx["accounts"] = len({p.login for p in positions})
    return render(request, "portal/summary.html", ctx)
