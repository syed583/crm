"""Live P/L board for staff: every user's balance, credit, equity, floating P/L and open positions, refreshed from MT5 every few seconds.

Scopes:
- crm: accounts the CRM knows (every active TradingAccount).
- all: every login on the MT5 server that has an open position right now (found through the groups), plus CRM accounts.
"""

from __future__ import annotations

from collections import defaultdict

from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone

from clients.models import TradingAccount
from core.decorators import money_role_required
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group

MAX_ALL_LOGINS = 400


def _rows_for_logins(svc, logins: dict[int, dict], positions_by_login: dict[int, list]) -> list[dict]:
    rows = []
    for login, meta in logins.items():
        try:
            st = svc.account_state(login)
        except ManagerServiceError as exc:
            rows.append({**meta, "login": login, "error": str(exc)[:80]})
            continue
        pos = positions_by_login.get(login, [])
        floating = round(sum(p.profit for p in pos), 2)
        rows.append({**meta, "login": login, "balance": round(st.balance, 2), "credit": round(st.credit, 2), "equity": round(st.equity, 2),
                     "margin": round(st.margin, 2), "margin_free": round(st.margin_free, 2), "floating": floating, "positions": len(pos),
                     "lots": round(sum(p.volume_lots for p in pos), 2),
                     "margin_level": round(100.0 * st.equity / st.margin, 1) if st.margin > 0 else None})
    return rows


def compute(scope: str) -> dict:
    out = {"scope": scope, "at": timezone.now().strftime("%H:%M:%S"), "rows": [], "positions": [], "error": "", "truncated": False}
    crm_accounts = {a.login: a for a in TradingAccount.objects.filter(status="active").select_related("client__user", "group", "product")}
    try:
        with get_manager_service() as svc:
            logins: dict[int, dict] = {}
            positions_by_login: dict[int, list] = defaultdict(list)
            for login, a in crm_accounts.items():
                if a.backend != svc.backend:
                    continue
                logins[login] = {"client": str(a.client), "client_id": a.client_id, "account_id": a.pk, "group": a.group.short_name,
                                 "product": str(a.product) if a.product else "", "in_crm": True}
                for p in svc.positions(login):
                    positions_by_login[login].append(p)
            if scope == "all":
                mappings = {m.group_id: m for m in GroupMapping.objects.all()}
                groups = MT5Group.objects.filter(present_in_last_import=True, account_count__gt=0)
                for g in groups:
                    m = mappings.get(g.pk)
                    if m and m.kind == "coverage":
                        continue
                    for p in svc.positions_in_group(g.name):
                        if p.login in crm_accounts:
                            continue
                        if p.login not in logins:
                            if len(logins) >= MAX_ALL_LOGINS:
                                out["truncated"] = True
                                continue
                            logins[p.login] = {"client": "", "client_id": None, "account_id": None, "group": g.short_name, "product": "", "in_crm": False}
                        positions_by_login[p.login].append(p)
            out["rows"] = _rows_for_logins(svc, logins, positions_by_login)
            allpos = [p for plist in positions_by_login.values() for p in plist]
            allpos.sort(key=lambda p: -abs(p.profit))
            out["positions"] = [{"login": p.login, "client": logins.get(p.login, {}).get("client", ""), "ticket": p.ticket, "symbol": p.symbol,
                                 "side": p.side, "lots": round(p.volume_lots, 2), "open": p.price_open, "current": p.price_current,
                                 "swap": round(p.swap, 2), "profit": round(p.profit, 2)} for p in allpos[:200]]
    except ManagerServiceError as exc:
        out["error"] = str(exc)
    rows = [r for r in out["rows"] if "error" not in r]
    out["totals"] = {k: round(sum(r[k] for r in rows), 2) for k in ("balance", "credit", "equity", "floating", "lots")}
    out["totals"]["accounts"] = len(out["rows"])
    out["totals"]["in_market"] = sum(1 for r in rows if r["positions"])
    out["totals"]["positions"] = sum(r["positions"] for r in rows)
    out["rows"].sort(key=lambda r: -abs(r.get("floating", 0) or 0))
    return out


@money_role_required
def live_pnl(request):
    scope = "all" if request.GET.get("scope") == "all" else "crm"
    return render(request, "portal/live_pnl.html", {"scope": scope, "interval": int(request.GET.get("every", 10) or 10)})


@money_role_required
def live_pnl_json(request):
    scope = "all" if request.GET.get("scope") == "all" else "crm"
    return JsonResponse(compute(scope))
