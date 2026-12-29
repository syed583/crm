"""Live P/L board for staff: every user's balance, credit, equity, floating P/L and open positions, refreshed from MT5 every few seconds.

Scopes:
- crm:    accounts the CRM knows (every active TradingAccount).
- all:    every login on the MT5 server with an open position right now (one masked request for "*"), plus CRM accounts.
- group:  every user in one MT5 group, with or without positions.
- folder: every user in all groups under a prefix (mask "prefix*").

MT5 group masks make each of these two or three server round trips, so a refresh takes about a second.
"""

from __future__ import annotations

import time
from collections import defaultdict

from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.shortcuts import render
from django.utils import timezone

from core.parsing import safe_int
from clients.models import TradingAccount
from core.decorators import money_role_required, role_required
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group

MAX_LOGINS = 1000
SCOPES = ("crm", "all", "everyone", "group", "folder")
BS = chr(92)


def _short(name: str) -> str:
    return name.split(BS)[-1]


DEFAULT_SCOPE = "everyone"  # every MT5 account, the view that matches the broker's risk system totals


BOOKS = (("A", "A-book"), ("B", "B-book"), ("mixed", "Mixed"), ("unset", "Book not set"))


def compute(scope: str, group: str = "", period=None) -> dict:
    t0 = time.time()
    out = {"scope": scope, "group": group, "at": timezone.now().strftime("%H:%M:%S"), "rows": [], "positions": [], "groups": [],
           "error": "", "truncated": False, "seconds": 0.0, "positions_reread": 0}
    crm = {a.login: a for a in TradingAccount.objects.filter(status="active").select_related("client__user", "group", "product")}
    mappings = list(GroupMapping.objects.select_related("group"))
    kind_of_group = {m.group.name: m.kind for m in mappings}
    book_of_group = {m.group.name: m.book for m in mappings}
    currency_of_group = {g.name: (g.currency or "USD").upper() for g in MT5Group.objects.all()}
    coverage = {g for g, k in kind_of_group.items() if k == "coverage"}

    def kind_for(group_name: str) -> str:
        """real / demo / internal, from the group mapping first, else from the group's top folder."""
        k = kind_of_group.get(group_name, "")
        if k == "live":
            return "real"
        if k in ("demo", "internal"):
            return k
        top = group_name.split(BS)[0].lower()
        return "demo" if top.startswith("demo") else "real"

    def book_for(group_name: str) -> str:
        """A / B / mixed / unset for a real account's group, as set on the group mapping; "" for demo and internal."""
        if kind_for(group_name) != "real":
            return ""
        return book_of_group.get(group_name) or "unset"
    logins: dict[int, dict] = {}
    positions_by_login: dict[int, list] = defaultdict(list)
    group_of: dict[int, str] = {}

    def meta_for(login: int, group_name: str, name: str = "") -> dict:
        a = crm.get(login)
        return {"client": str(a.client) if a else (name or ""), "client_id": a.client_id if a else None, "account_id": a.pk if a else None,
                "group": _short(group_name), "group_full": group_name, "kind": kind_for(group_name), "book": book_for(group_name),
                "currency": currency_of_group.get(group_name, "USD"),
                "product": str(a.product) if a and a.product else "", "in_crm": bool(a)}

    try:
        with get_manager_service() as svc:
            if scope in ("group", "folder") and group:
                mask = group if scope == "group" else group + "*"
                for u in svc.users_in_group(mask):
                    if u.group in coverage:
                        continue
                    if len(logins) >= MAX_LOGINS:
                        out["truncated"] = True
                        break
                    logins[u.login] = meta_for(u.login, u.group, u.name)
                    group_of[u.login] = u.group
                for p in svc.positions_in_group(mask):
                    if p.login in logins:
                        positions_by_login[p.login].append(p)
            else:
                for login, a in crm.items():
                    if a.backend == svc.backend:
                        logins[login] = meta_for(login, a.group.name)
                        group_of[login] = a.group.name
                if scope == "everyone":
                    # every account on the server (with or without positions): two masked requests
                    for u in svc.users_in_group("*"):
                        if u.group in coverage or u.login in logins:
                            continue
                        if len(logins) >= MAX_LOGINS:
                            out["truncated"] = True
                            break
                        logins[u.login] = meta_for(u.login, u.group, u.name)
                        group_of[u.login] = u.group
                    for p in svc.positions_in_group("*"):
                        if p.login in logins:
                            positions_by_login[p.login].append(p)
                elif scope == "all":
                    allpos = svc.positions_in_group("*")
                    # logins with open positions that the CRM does not know: find their group names in one masked user request
                    unknown = {p.login for p in allpos} - set(logins)
                    if unknown:
                        for u in svc.users_in_group("*"):
                            if u.login in unknown and u.group not in coverage:
                                logins[u.login] = meta_for(u.login, u.group, u.name)
                                group_of[u.login] = u.group
                    for p in allpos:
                        if p.login in logins:
                            positions_by_login[p.login].append(p)
                else:
                    for login in list(logins):
                        positions_by_login[login].extend(svc.positions(login))
            states = svc.account_states(list(logins))
            # an account whose equity shows open trades but whose positions did not come with the group request: ask for it alone
            for login in logins:
                st = states.get(login)
                if st is not None and abs(st.equity - st.balance - st.credit) > 0.005 and not positions_by_login.get(login):
                    positions_by_login[login] = list(svc.positions(login))
                    out["positions_reread"] += 1
    except ManagerServiceError as exc:
        out["error"] = str(exc)
        states = {}

    for login, meta in logins.items():
        st = states.get(login)
        pos = positions_by_login.get(login, [])
        if st is None:
            out["rows"].append({**meta, "login": login, "error": "no account data from MT5"})
            continue
        out["rows"].append({**meta, "login": login, "balance": round(st.balance, 2), "credit": round(st.credit, 2), "equity": round(st.equity, 2),
                            "margin": round(st.margin, 2), "margin_free": round(st.margin_free, 2),
                            # floating P/L as MT5 counts it (profit, swap and commission of the open trades): equity minus balance and credit
                            "floating": round(st.equity - st.balance - st.credit, 2), "swap": round(sum(p.swap for p in pos), 2), "positions": len(pos), "lots": round(sum(p.volume_lots for p in pos), 2),
                            "margin_level": round(100.0 * st.equity / st.margin, 1) if st.margin > 0 else None})
    allpos = sorted((p for pl in positions_by_login.values() for p in pl), key=lambda p: -abs(p.profit))
    out["positions"] = [{"login": p.login, "client": logins.get(p.login, {}).get("client", ""), "ticket": p.ticket, "symbol": p.symbol, "side": p.side,
                         "lots": round(p.volume_lots, 2), "open": p.price_open, "current": p.price_current, "swap": round(p.swap, 2),
                         "profit": round(p.profit, 2)} for p in allpos[:200]]
    if True:
        per = defaultdict(lambda: {"accounts": 0, "positions": 0, "floating": 0.0, "balance": 0.0, "equity": 0.0})
        for r in out["rows"]:
            if "error" in r:
                continue
            g = per[group_of.get(r["login"], "")]
            g["accounts"] += 1; g["positions"] += r["positions"]; g["floating"] += r["floating"]; g["balance"] += r["balance"]; g["equity"] += r["equity"]
        out["groups"] = [{"group": k, "kind": kind_for(k), "book": book_for(k), "currency": currency_of_group.get(k, "USD"),
                          **{kk: round(vv, 2) if isinstance(vv, float) else vv for kk, vv in v.items()}} for k, v in sorted(per.items())]
    rows = [r for r in out["rows"] if "error" not in r]
    if period:
        from mt5.period import blank, figures
        found, err = figures(*period)
        for r in rows:
            r["period"] = found.get(r["login"], blank())
        out["period"] = {"from": period[0].isoformat(), "to": period[1].isoformat(), "error": err}
    # A-book / B-book split of the real money (USD, demo and internal left out); every real account lands in exactly one book
    out["books"] = []
    for key, label in BOOKS:
        rs = [r for r in rows if r.get("book") == key and r.get("currency", "USD") == "USD"]
        b = {"book": key, "label": label, "accounts": len(rs), "positions": sum(r["positions"] for r in rs),
             **{k: round(sum(r[k] for r in rs), 2) for k in ("balance", "credit", "equity", "floating", "lots")}}
        if period:
            for k in ("pl", "gross", "swap", "commission", "fees", "trades", "deposits", "withdrawals", "credit_in", "credit_out"):
                b["period_" + k] = round(sum(r["period"][k] for r in rs), 2)
        out["books"].append(b)
    loose = [r for r in rows if kind_of_group.get(r["group_full"], "unassigned") in ("", "unassigned")]
    known = set(currency_of_group)
    out["groups_not_in_crm"] = sorted({r["group_full"] for r in rows if r["group_full"] not in known})   # on MT5 but not imported yet
    out["unmapped"], out["unmapped_groups"] = len(loose), len({r["group_full"] for r in loose})     # counted as real or demo by folder name only
    usd = [r for r in rows if r.get("currency", "USD") == "USD" and r.get("kind") != "demo"]   # practice money stays out of totals
    other = [r for r in rows if r.get("currency", "USD") != "USD"]
    out["totals"] = {k: round(sum(r[k] for r in usd), 2) for k in ("balance", "credit", "equity", "floating", "swap", "lots")}
    out["totals"].update({"accounts": len(out["rows"]), "in_market": sum(1 for r in rows if r["positions"]), "positions": sum(r["positions"] for r in rows),
                          "usd_accounts": len(usd)})
    by_ccy = defaultdict(lambda: {"accounts": 0, "balance": 0.0, "equity": 0.0, "floating": 0.0})
    for r in other:
        c = by_ccy[r["currency"]]
        c["accounts"] += 1; c["balance"] += r["balance"]; c["equity"] += r["equity"]; c["floating"] += r["floating"]
    out["other_currencies"] = [{"currency": k, **{kk: round(vv, 2) if isinstance(vv, float) else vv for kk, vv in v.items()}} for k, v in sorted(by_ccy.items())]
    out["rows"].sort(key=lambda r: -abs(r.get("floating", 0) or 0))
    out["seconds"] = round(time.time() - t0, 1)
    return out


def _folders(groups):
    """Folder prefixes (e.g. real > MX, real > MX > MX-A) with the number of groups under each."""
    counts = defaultdict(int)
    for g in groups:
        parts = g.name.split(BS)
        for i in range(1, len(parts)):
            counts[BS.join(parts[:i])] += 1
    return sorted((k, v) for k, v in counts.items() if v > 1)


@money_role_required
def live_pnl(request):
    scope = request.GET.get("scope") if request.GET.get("scope") in SCOPES else DEFAULT_SCOPE
    group = request.GET.get("group", "")
    groups = list(MT5Group.objects.filter(present_in_last_import=True, account_count__gt=0).order_by("name"))
    folders = _folders(groups)
    if scope == "folder":
        n = dict(folders).get(group, sum(1 for g in groups if g.name.startswith(group)))
        selection = f"Folder {group} ({n} groups)"
    elif scope == "group":
        g = next((x for x in groups if x.name == group), None)
        selection = f"Group {group} ({g.account_count} accounts)" if g else f"Group {group}"
    elif scope == "all":
        selection = "All MT5 users in the market"
    elif scope == "everyone":
        selection = "All MT5 accounts"
    else:
        selection = "CRM clients"
    from clients.views_staff import _period_from
    period = _period_from(request)
    unset = (GroupMapping.objects.filter(group__present_in_last_import=True, group__account_count__gt=0, kind="live", book="").count())
    return render(request, "portal/live_pnl.html", {"scope": scope, "group": group, "interval": min(safe_int(request.GET.get("every"), 10, 5), 3600),
                                                    "groups": groups, "folders": folders, "selection": selection, "period": period,
                                                    "date_from": period[0].isoformat() if period else "", "date_to": period[1].isoformat() if period else "",
                                                    "unset_books": unset})


@money_role_required
def trading_now(request):
    """Every MT5 user with an open trade right now, in the CRM or not (the data comes from the Live P/L feed; nothing is written)."""
    from core.models import has_role
    return render(request, "portal/trading_now.html", {"interval": min(safe_int(request.GET.get("every"), 10, 5), 3600), "is_owner": has_role(request.user, "Owner")})


@money_role_required
def trading_now_json(request):
    """The Live P/L feed (users with open trades) plus, for each user, whether MT5 trading is allowed and whether the client may log in to the CRM."""
    data = compute("all")
    if not data["error"] and data["rows"]:
        from clients.models import Client
        state = {}
        try:
            with get_manager_service() as svc:
                state = {u.login: u for u in svc.users_in_group("*")}
        except ManagerServiceError as exc:
            data["error"] = str(exc)
        ids = [r["client_id"] for r in data["rows"] if r.get("client_id")]
        active = {c.pk: c.user.is_active for c in Client.objects.filter(pk__in=ids).select_related("user")}
        for r in data["rows"]:
            u = state.get(r["login"])
            r["mt5_trading"] = None if u is None else not u.trade_disabled
            r["crm_login"] = active.get(r.get("client_id"))
    return JsonResponse(data)


@role_required("Owner")
@require_POST
def trading_now_toggle(request):
    """Disable or enable one user: stop (or allow) new trading on MT5 and block (or allow) the client's CRM login. Owner only; open positions are never touched."""
    from clients.models import log
    login = safe_int(request.POST.get("login"), 0, 1)
    action = request.POST.get("action")
    if not login or action not in ("disable", "enable"):
        return JsonResponse({"ok": False, "message": "Nothing was done: the login or the action is not valid."}, status=400)
    allowed = action == "enable"
    account = TradingAccount.objects.filter(login=login).select_related("client__user", "group").first()
    group_name = account.group.name if account else ""
    try:
        with get_manager_service() as svc:
            info = svc.user_info(login)
            if info is None:
                return JsonResponse({"ok": False, "message": f"Login {login} was not found on the MT5 server. Nothing was changed."}, status=404)
            group_name = info.group
            mapping = GroupMapping.objects.filter(group__name=group_name).first()
            if mapping and mapping.kind in ("coverage", "internal"):
                return JsonResponse({"ok": False, "message": f"{login} is in a {mapping.kind} group ({_short(group_name)}), not a client group. It cannot be disabled here."}, status=400)
            svc.set_trading(login, allowed)
    except ManagerServiceError as exc:
        return JsonResponse({"ok": False, "message": f"MT5 refused: {exc}. Nothing was changed."}, status=502)
    crm = ""
    if account and not account.client.user.is_staff:
        user = account.client.user
        if user.is_active != allowed:
            user.is_active = allowed
            user.save(update_fields=["is_active"])
        crm = ", CRM login " + ("allowed" if allowed else "blocked")
    log("trading_enabled" if allowed else "trading_disabled", actor=request.user, client=account.client if account else None, account=account, request=request,
        detail=f"login {login} ({_short(group_name)}): MT5 new trading {'allowed' if allowed else 'stopped'}{crm}")
    return JsonResponse({"ok": True, "message": f"Login {login}: new trading on MT5 " + ("allowed" if allowed else "stopped") + (crm or ".")})


@money_role_required
def live_pnl_json(request):
    from clients.views_staff import _period_from
    scope = request.GET.get("scope") if request.GET.get("scope") in SCOPES else DEFAULT_SCOPE
    return JsonResponse(compute(scope, request.GET.get("group", ""), _period_from(request)))
