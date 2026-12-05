"""Live book view for Owner/Finance (PRD 5C), split in two sides:
left  = A-book: client positions passed to the liquidity provider, plus the LP / coverage accounts that carry the hedge;
right = B-book: client positions the broker holds, with the broker's live P/L (the opposite of the clients' floating).
Groups mapped Mixed or with no book are listed separately so nothing is hidden."""

from __future__ import annotations

from collections import defaultdict

from django.shortcuts import render

from core.decorators import money_role_required
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group


def _side(name: str):
    return {"name": name, "groups": [], "symbols": defaultdict(lambda: {"buy": 0.0, "sell": 0.0, "floating": 0.0, "positions": 0}),
            "floating": 0.0, "positions": 0, "accounts": 0, "accounts_in_market": 0, "equity": 0.0, "net_lots": 0.0}


@money_role_required
def books_live(request):
    ctx = {"error": "", "lp": [], "lp_totals": {"balance": 0.0, "equity": 0.0, "floating": 0.0, "accounts": 0, "positions": 0}}
    sides = {"A": _side("Passed to LP (A-book)"), "B": _side("Held by the broker (B-book)"), "other": _side("Mixed or book not set")}
    mappings = {m.group_id: m for m in GroupMapping.objects.select_related("group", "product")}
    groups = list(MT5Group.objects.filter(present_in_last_import=True, account_count__gt=0))
    try:
        with get_manager_service() as svc:
            all_positions = svc.positions_in_group("*")
            by_group_name: dict[str, list] = defaultdict(list)
            login_group: dict[int, str] = {}
            coverage_names = {g.name for g in groups if (m := mappings.get(g.pk)) and m.kind == "coverage"}
            # one masked user request gives every login's group, so positions can be split by group without 68 calls
            for u in svc.users_in_group("*"):
                login_group[u.login] = u.group
            for p in all_positions:
                by_group_name[login_group.get(p.login, "")].append(p)
            for g in groups:
                m = mappings.get(g.pk)
                if g.name in coverage_names:
                    for u in svc.users_in_group(g.name):
                        pos = by_group_name.get(g.name, [])
                        pos = [p for p in pos if p.login == u.login]
                        floating = sum(p.profit for p in pos)
                        ctx["lp"].append({"group": g.name, "login": u.login, "name": u.name, "balance": u.balance, "equity": u.equity or u.balance,
                                          "floating": floating, "positions": len(pos)})
                        ctx["lp_totals"]["balance"] += u.balance; ctx["lp_totals"]["equity"] += (u.equity or u.balance)
                        ctx["lp_totals"]["floating"] += floating; ctx["lp_totals"]["accounts"] += 1; ctx["lp_totals"]["positions"] += len(pos)
                    continue
                code = m.book if m and m.book in ("A", "B") else "other"
                side = sides[code]
                positions = by_group_name.get(g.name, [])
                floating = sum(p.profit for p in positions)
                net = sum(p.volume_lots if p.side == "buy" else -p.volume_lots for p in positions)
                side["groups"].append({"group": g.name, "book": m.get_book_display() if m and m.book else "not set", "accounts": g.account_count,
                                       "equity": g.equity_total, "positions": len(positions), "in_market": len({p.login for p in positions}),
                                       "floating": round(floating, 2), "net_lots": round(net, 2), "broker_pnl": round(-floating, 2) if code == "B" else None})
                side["floating"] += floating; side["positions"] += len(positions); side["accounts"] += g.account_count
                side["accounts_in_market"] += len({p.login for p in positions}); side["equity"] += g.equity_total; side["net_lots"] += net
                for p in positions:
                    s = side["symbols"][p.symbol]
                    s["buy" if p.side == "buy" else "sell"] += p.volume_lots
                    s["floating"] += p.profit
                    s["positions"] += 1
    except ManagerServiceError as exc:
        ctx["error"] = str(exc)
    for code, side in sides.items():
        side["symbol_rows"] = sorted(((sym, {**v, "net": round(v["buy"] - v["sell"], 2), "broker": round(-v["floating"], 2)}) for sym, v in side["symbols"].items()),
                                     key=lambda x: -abs(x[1]["net"]))
        side["groups"].sort(key=lambda r: -abs(r["floating"]))
        side["broker_pnl"] = -side["floating"] if code == "B" else None
        del side["symbols"]
    ctx["a"], ctx["b"], ctx["other"] = sides["A"], sides["B"], sides["other"]
    # LP side check: the LP accounts should carry the opposite of the A-book clients' floating
    ctx["hedge_gap"] = round(ctx["lp_totals"]["floating"] + sides["A"]["floating"], 2) if ctx["lp"] else None
    return render(request, "portal/books.html", ctx)
