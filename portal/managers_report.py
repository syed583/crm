"""Reports > Managers: for each manager, their accounts and the money that moved, with the accounts or clients listed under them.

Two views:
  * By MT5 manager (Owner and Finance): the manager is the folder after 'real' in the MT5 group name (MX, SC, BB, ...).
    Every real MT5 account counts, whether or not it is linked to a CRM client. Balance, equity, credit and floating P/L come
    from MT5 now; deposits, withdrawals and credit given or removed come from MT5's own balance and credit records in the
    period, so money done directly in MT5 Manager is counted too. MT5 is only read.
  * By CRM account manager: the rest of this note.

A client's manager is the "Account manager / sales owner" set on the client (Client.owner). Clients without one are shown
under "No manager". Money is completed deposits and withdrawals on real accounts in the period (moves between a client's own
accounts are not counted), the same rule as the other reports. Balance, equity and floating P/L are the live accounts' last
values from the 15-minute MT5 refresh. Trading volume is read from MT5 (read only) only when asked for.

Owner and Finance see every manager. Anyone else sees only their own clients.
"""

from __future__ import annotations

import calendar
import csv
from collections import defaultdict
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import Count, Sum
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from clients.decorators import staff_required
from clients.models import Client, TradingAccount, Transaction
from core.models import MONEY_ROLES, has_role
from core.parsing import spreadsheet_row
from mt5.manager_service import ManagerServiceError, get_manager_service

from .reports import _period, _real_money

NO_MANAGER = 0


def _volume(since, logins_of_client: dict[int, set]) -> tuple[dict[int, float], str]:
    """{client id: lots traded on real accounts since the date}, read from MT5. Returns an error text instead when MT5 cannot be read."""
    from mt5.instruments import rebate_lots, standard_sizes
    client_of = {login: cid for cid, logins in logins_of_client.items() for login in logins}
    lots: dict[int, float] = defaultdict(float)
    try:
        with get_manager_service() as svc:
            contracts = svc.contract_sizes()
            standard = standard_sizes(contracts)
            deals = svc.deals_in_group("*", calendar.timegm(since.utctimetuple()), calendar.timegm(timezone.now().utctimetuple()))
    except ManagerServiceError as exc:
        return {}, str(exc)
    for d in deals:
        cid = client_of.get(d.login)
        if cid is not None and d.action in (0, 1):
            lots[cid] += rebate_lots(d.symbol, d.volume_lots, contracts.get(d.symbol), standard)
    return {cid: round(v, 2) for cid, v in lots.items()}, ""


def build(user, days: int, since, *, with_volume: bool = False) -> dict:
    sees_all = has_role(user, *MONEY_ROLES)
    clients = Client.objects.select_related("user", "owner")
    if not sees_all:
        clients = clients.filter(owner=user)
    clients = list(clients)
    ids = [c.pk for c in clients]

    live = defaultdict(lambda: {"live": 0, "demo": 0, "balance": 0.0, "equity": 0.0, "floating": 0.0, "credit": 0.0, "logins": set(), "accounts": []})
    for a in (TradingAccount.objects.filter(client_id__in=ids, status="active").order_by("kind", "login")
              .values("client_id", "kind", "login", "last_balance", "last_equity", "last_profit", "last_credit", "currency", "group__name")):
        row = live[a["client_id"]]
        row["accounts"].append({"login": a["login"], "kind": a["kind"], "group": a["group__name"], "currency": a["currency"],
                                "balance": a["last_balance"], "equity": a["last_equity"], "credit": a["last_credit"], "floating": a["last_profit"]})
        if a["kind"] == "live":
            row["live"] += 1
            row["logins"].add(a["login"])
            if a["currency"] == "USD":                       # totals in dollars only; cent and other currencies are left out
                row["balance"] += a["last_balance"] or 0
                row["equity"] += a["last_equity"] or 0
                row["floating"] += a["last_profit"] or 0
                row["credit"] += a["last_credit"] or 0
        else:
            row["demo"] += 1

    money = defaultdict(lambda: {"deposits": Decimal("0"), "deposit_count": 0, "withdrawals": Decimal("0"), "withdrawal_count": 0})
    for m in (_real_money(since).filter(client_id__in=ids, type__in=("deposit", "withdrawal"))
              .values("client_id", "type").annotate(n=Count("id"), amount=Sum("amount"))):
        row = money[m["client_id"]]
        if m["type"] == "deposit":
            row["deposits"], row["deposit_count"] = m["amount"] or Decimal("0"), m["n"]
        else:
            row["withdrawals"], row["withdrawal_count"] = m["amount"] or Decimal("0"), m["n"]

    credit = defaultdict(lambda: {"credit_given": Decimal("0"), "credit_removed": Decimal("0")})
    for m in (Transaction.objects.filter(status="completed", reviewed_at__gte=since, client_id__in=ids, type__in=("credit_in", "credit_out"))
              .exclude(account__kind="demo").values("client_id", "type").annotate(amount=Sum("amount"))):
        credit[m["client_id"]]["credit_given" if m["type"] == "credit_in" else "credit_removed"] = m["amount"] or Decimal("0")

    lots, volume_error = ({}, "")
    if with_volume:
        lots, volume_error = _volume(since, {cid: r["logins"] for cid, r in live.items() if r["logins"]})

    managers: dict[int, dict] = {}
    for c in clients:
        key = c.owner_id or NO_MANAGER
        m = managers.setdefault(key, {"id": key, "name": (c.owner.get_full_name() or c.owner.username) if c.owner else "No manager",
                                      "clients": [], "client_count": 0, "verified": 0, "live": 0, "demo": 0, "deposits": Decimal("0"),
                                      "deposit_count": 0, "withdrawals": Decimal("0"), "withdrawal_count": 0, "balance": 0.0, "equity": 0.0,
                                      "floating": 0.0, "lots": 0.0, "funded": 0, "credit": 0.0, "credit_given": Decimal("0"), "credit_removed": Decimal("0")})
        a, mo, cr = live[c.pk], money[c.pk], credit[c.pk]
        row = {"client": c, "live": a["live"], "demo": a["demo"], "balance": a["balance"], "equity": a["equity"], "floating": a["floating"],
               "credit": a["credit"], "credit_given": cr["credit_given"], "credit_removed": cr["credit_removed"], "accounts": a["accounts"],
               "deposits": mo["deposits"], "deposit_count": mo["deposit_count"], "withdrawals": mo["withdrawals"],
               "withdrawal_count": mo["withdrawal_count"], "net": mo["deposits"] - mo["withdrawals"], "lots": lots.get(c.pk, 0.0)}
        m["clients"].append(row)
        m["client_count"] += 1
        m["verified"] += 1 if c.kyc_status == Client.KYC.APPROVED else 0
        m["funded"] += 1 if mo["deposit_count"] else 0
        for k in ("live", "demo", "balance", "equity", "floating", "deposits", "deposit_count", "withdrawals", "withdrawal_count", "lots",
                  "credit", "credit_given", "credit_removed"):
            m[k] += row[k]
    # staff who manage nobody yet still show, so the Owner sees the whole team (only for those who see everyone)
    if sees_all:
        team = get_user_model().objects.filter(is_staff=True, is_active=True, groups__name__in=("Sales", "Support", "Owner")).distinct()
        for u in team:
            managers.setdefault(u.pk, {"id": u.pk, "name": u.get_full_name() or u.username, "clients": [], "client_count": 0, "verified": 0,
                                       "live": 0, "demo": 0, "deposits": Decimal("0"), "deposit_count": 0, "withdrawals": Decimal("0"),
                                       "withdrawal_count": 0, "balance": 0.0, "equity": 0.0, "floating": 0.0, "lots": 0.0, "funded": 0,
                                       "credit": 0.0, "credit_given": Decimal("0"), "credit_removed": Decimal("0")})
    rows = sorted(managers.values(), key=lambda m: (m["id"] == NO_MANAGER, -m["deposits"], -m["client_count"], m["name"].lower()))
    for m in rows:
        m["net"] = m["deposits"] - m["withdrawals"]
        m["clients"].sort(key=lambda r: (-r["deposits"], -r["equity"], str(r["client"]).lower()))
    totals = {k: sum(m[k] for m in rows) for k in ("client_count", "verified", "live", "demo", "deposits", "deposit_count", "withdrawals",
                                                    "withdrawal_count", "balance", "equity", "floating", "lots", "funded", "credit",
                                                    "credit_given", "credit_removed")}
    totals["net"] = totals["deposits"] - totals["withdrawals"]
    return {"managers": rows, "totals": totals, "sees_all": sees_all, "with_volume": with_volume, "volume_error": volume_error}


# ---------------------------------------------------------------- by MT5 manager (the group folder)

DEALS_CACHE_SECONDS = 300
NOT_REAL = ("demo", "coverage")


def mt5_manager(group: str) -> str:
    """The manager of an MT5 group: the folder after 'real' (real\\MX\\MX-A\\... -> MX). A group with no folder is its own name."""
    parts = [p for p in (group or "").split("\\") if p]
    return parts[1] if len(parts) >= 3 else (parts[-1] if parts else "?")


def _mt5_money(days: int, since, with_volume: bool) -> tuple[dict, str]:
    """{login: deposits, withdrawals, credit given and removed, lots} from MT5's own records since the date. Cached 5 minutes."""
    from django.core.cache import cache
    key = f"reports.managers.mt5.{days}.{int(with_volume)}"
    cached = cache.get(key)
    if cached is not None:
        return cached, ""
    out: dict[int, dict] = defaultdict(lambda: {"deposits": 0.0, "deposit_count": 0, "withdrawals": 0.0, "withdrawal_count": 0,
                                                "credit_given": 0.0, "credit_removed": 0.0, "lots": 0.0})
    try:
        with get_manager_service() as svc:
            deals = svc.deals_in_group("*", calendar.timegm(since.utctimetuple()), calendar.timegm(timezone.now().utctimetuple()))
            if with_volume:
                from mt5.instruments import rebate_lots, standard_sizes
                contracts = svc.contract_sizes()
                standard = standard_sizes(contracts)
    except ManagerServiceError as exc:
        return {}, str(exc)
    for d in deals:
        row = out[d.login]
        if d.action == 2 and d.profit > 0:            # balance in: a deposit
            row["deposits"] += d.profit; row["deposit_count"] += 1
        elif d.action == 2 and d.profit < 0:          # balance out: a withdrawal
            row["withdrawals"] += -d.profit; row["withdrawal_count"] += 1
        elif d.action == 3 and d.profit > 0:          # credit given
            row["credit_given"] += d.profit
        elif d.action == 3 and d.profit < 0:          # credit taken back
            row["credit_removed"] += -d.profit
        elif with_volume and d.action in (0, 1):
            row["lots"] += rebate_lots(d.symbol, d.volume_lots, contracts.get(d.symbol), standard)
    out = dict(out)
    cache.set(key, out, DEALS_CACHE_SECONDS)
    return out, ""


def build_mt5(days: int, since, *, with_volume: bool = False) -> dict:
    from clients.views_staff import _mt5_users_rows
    try:
        rows = _mt5_users_rows()["rows"]
    except ManagerServiceError as exc:
        return {"managers": [], "totals": {}, "error": str(exc), "volume_error": ""}
    money, error = _mt5_money(days, since, with_volume)
    blank = {"deposits": 0.0, "deposit_count": 0, "withdrawals": 0.0, "withdrawal_count": 0, "credit_given": 0.0, "credit_removed": 0.0, "lots": 0.0}
    managers: dict[str, dict] = {}
    for r in rows:
        if r["group"].lower().startswith(NOT_REAL) or r["kind"] in ("demo", "coverage", "internal"):
            continue
        code = mt5_manager(r["group"])
        m = managers.setdefault(code, {"id": code, "name": code, "accounts": [], "account_count": 0, "in_crm": 0, "groups": set(),
                                       "balance": 0.0, "equity": 0.0, "credit": 0.0, "floating": 0.0, **blank, "non_usd": 0})
        mo = money.get(r["login"], blank)
        acc = {"row": r, "client": r["client"], "floating": r.get("profit") or 0.0, **mo}
        m["accounts"].append(acc)
        m["account_count"] += 1
        m["in_crm"] += 1 if r["client"] else 0
        m["groups"].add(r["group"])
        if r["currency"] == "USD":                      # money totals in dollars only; cent and other currencies are listed but not added
            for k in ("balance", "equity", "credit"):
                m[k] += r[k] or 0
            m["floating"] += acc["floating"]
            for k in blank:
                m[k] += mo[k]
        else:
            m["non_usd"] += 1
    out = sorted(managers.values(), key=lambda m: (-m["deposits"], -m["equity"], m["name"].lower()))
    for m in out:
        m["net"] = m["deposits"] - m["withdrawals"]
        m["group_count"] = len(m.pop("groups"))
        m["accounts"].sort(key=lambda a: (-(a["deposits"]), -(a["row"]["equity"] or 0), a["row"]["login"]))
    keys = ("account_count", "in_crm", "balance", "equity", "credit", "floating", "deposits", "deposit_count", "withdrawals", "withdrawal_count",
            "credit_given", "credit_removed", "lots", "non_usd")
    totals = {k: sum(m[k] for m in out) for k in keys}
    totals["net"] = totals["deposits"] - totals["withdrawals"]
    return {"managers": out, "totals": totals, "error": "", "volume_error": error}


@staff_required
def managers_report(request):
    days, since = _period(request)
    with_volume = request.GET.get("volume") == "1"
    can_mt5 = has_role(request.user, *MONEY_ROLES)
    view = "crm" if request.GET.get("by") == "crm" or not can_mt5 else "mt5"
    query = request.GET.copy()
    for k in ("volume", "csv"):
        query.pop(k, None)
    common = {"days": days, "tab": "managers", "view": view, "can_mt5": can_mt5, "base_query": query.urlencode(), "open": request.GET.get("manager", ""),
              "with_volume": with_volume}
    if view == "mt5":
        data = build_mt5(days, since, with_volume=with_volume)
        if request.GET.get("csv") == "1":
            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = f'attachment; filename="mt5-managers-{days}-days.csv"'
            w = csv.writer(response)
            w.writerow(["MT5 manager", "login", "name", "group", "currency", "CRM client", "balance", "equity", "credit", "floating P/L",
                        f"deposits ({days} days)", f"withdrawals ({days} days)", f"credit given ({days} days)", f"credit removed ({days} days)"]
                       + (["lots"] if with_volume else []))
            for m in data["managers"]:
                for a in m["accounts"]:
                    r = a["row"]
                    w.writerow(spreadsheet_row([m["name"], r["login"], r["name"], r["group"], r["currency"], str(a["client"] or ""), r["balance"],
                                                r["equity"], r["credit"], a["floating"], round(a["deposits"], 2), round(a["withdrawals"], 2),
                                                round(a["credit_given"], 2), round(a["credit_removed"], 2)] + ([round(a["lots"], 2)] if with_volume else [])))
            return response
        return render(request, "portal/reports_managers_mt5.html", {**data, **common})
    data = build(request.user, days, since, with_volume=with_volume)
    if request.GET.get("csv") == "1":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="managers-{days}-days.csv"'
        w = csv.writer(response)
        w.writerow(["manager", "client", "email", "country", "KYC", "live accounts", "demo accounts", f"deposits ({days} days)", "deposit count",
                    f"withdrawals ({days} days)", "withdrawal count", "net", "balance USD", "equity USD", "floating P/L USD"]
                   + (["lots"] if with_volume else []))
        for m in data["managers"]:
            for r in m["clients"]:
                c = r["client"]
                w.writerow(spreadsheet_row([m["name"], str(c), c.email, c.country, c.get_kyc_status_display(), r["live"], r["demo"], r["deposits"],
                                            r["deposit_count"], r["withdrawals"], r["withdrawal_count"], r["net"], round(r["balance"], 2),
                                            round(r["equity"], 2), round(r["floating"], 2)] + ([r["lots"]] if with_volume else [])))
        return response
    return render(request, "portal/reports_managers.html", {**data, **common})
