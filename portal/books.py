"""Live book view for Owner/Finance (PRD 5C): coverage/LP accounts, A-book and B-book exposure and live P/L."""

from __future__ import annotations

from collections import defaultdict

from django.shortcuts import render

from core.decorators import money_role_required
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group


@money_role_required
def books_live(request):
    ctx = {"error": "", "lp": [], "lp_totals": {"balance": 0.0, "equity": 0.0, "floating": 0.0, "accounts": 0},
           "groups": [], "book_totals": {}, "symbols": []}
    mappings = {m.group_id: m for m in GroupMapping.objects.select_related("group", "product")}
    groups = list(MT5Group.objects.filter(present_in_last_import=True, account_count__gt=0))
    by_symbol = defaultdict(lambda: {"buy_lots": 0.0, "sell_lots": 0.0, "floating": 0.0, "book": {}})
    book_tot = defaultdict(lambda: {"groups": 0, "positions": 0, "accounts_with_positions": 0, "floating": 0.0, "net_lots": 0.0, "equity": 0.0})
    try:
        with get_manager_service() as svc:
            for g in groups:
                m = mappings.get(g.pk)
                kind = m.kind if m else "unassigned"
                book = "Coverage / LP" if kind == "coverage" else (m.get_book_display() if m and m.book else "Book not set")
                if kind == "coverage":
                    for u in svc.users_in_group(g.name):
                        st = svc.account_state(u.login)
                        pos = svc.positions(u.login)
                        floating = sum(p.profit for p in pos)
                        ctx["lp"].append({"group": g.name, "login": u.login, "name": u.name, "balance": st.balance, "equity": st.equity,
                                          "floating": floating, "positions": len(pos)})
                        for k, v in (("balance", st.balance), ("equity", st.equity), ("floating", floating)):
                            ctx["lp_totals"][k] += v
                        ctx["lp_totals"]["accounts"] += 1
                    continue
                positions = svc.positions_in_group(g.name)
                floating = sum(p.profit for p in positions)
                net = sum(p.volume_lots if p.side == "buy" else -p.volume_lots for p in positions)
                row = {"group": g.name, "book": book, "kind": kind, "accounts": g.account_count, "equity": g.equity_total,
                       "positions": len(positions), "accounts_with_positions": len({p.login for p in positions}),
                       "floating": round(floating, 2), "net_lots": round(net, 2),
                       "broker_pnl": round(-floating, 2) if book == "B-book" else None}
                ctx["groups"].append(row)
                bt = book_tot[book]
                bt["groups"] += 1; bt["positions"] += len(positions); bt["accounts_with_positions"] += row["accounts_with_positions"]
                bt["floating"] += floating; bt["net_lots"] += net; bt["equity"] += g.equity_total
                for p in positions:
                    s = by_symbol[p.symbol]
                    s["buy_lots" if p.side == "buy" else "sell_lots"] += p.volume_lots
                    s["floating"] += p.profit
                    s["book"][book] = s["book"].get(book, 0.0) + (p.volume_lots if p.side == "buy" else -p.volume_lots)
    except ManagerServiceError as exc:
        ctx["error"] = str(exc)
    for name, bt in book_tot.items():
        bt["broker_pnl"] = -bt["floating"] if name == "B-book" else None
    ctx["book_totals"] = sorted(book_tot.items())
    ctx["symbols"] = sorted(((sym, {**v, "net": v["buy_lots"] - v["sell_lots"]}) for sym, v in by_symbol.items()), key=lambda x: -abs(x[1]["net"]))[:40]
    ctx["groups"].sort(key=lambda r: -abs(r["floating"]))
    return render(request, "portal/books.html", ctx)
