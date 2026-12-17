"""Reports (PRD 6.6, 6.8): leads by source, conversion by stage, agent performance, funded per month,
deposits/withdrawals, group totals. CSV export for the money table."""

from __future__ import annotations

import csv
import time
from collections import defaultdict
from datetime import datetime, timedelta

from django.db.models import Count, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from core.parsing import safe_int
from core.parsing import spreadsheet_row
from clients.decorators import staff_required
from clients.models import Client, TradingAccount, Transaction
from core.decorators import money_role_required
from core.models import MONEY_ROLES, has_role
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group
from sales.models import Activity, Lead, Stage, Task


def _period(request):
    days = min(safe_int(request.GET.get("days"), 30, 1), 3650)
    return days, timezone.now() - timedelta(days=days)


def _money_range(request):
    """The period of the Money in & out tab: Today, From / To dates (whole days, our time), or the last N days. Returns (days, since, until, label, params)."""
    from django.utils.dateparse import parse_date
    now = timezone.now()
    midnight = lambda d: timezone.make_aware(datetime.combine(d, datetime.min.time()))          # noqa: E731
    if request.GET.get("today"):
        today = timezone.localdate()
        return 1, midnight(today), None, "Today", "today=1"
    start, end = parse_date(request.GET.get("gfrom") or ""), parse_date(request.GET.get("gto") or "")
    if start or end:
        since = midnight(start) if start else None
        until = midnight(end + timedelta(days=1)) if end else None
        label = f"{start.isoformat() if start else 'the beginning'} to {end.isoformat() if end else 'today'}"
        params = "&".join(p for p in (f"gfrom={start.isoformat()}" if start else "", f"gto={end.isoformat()}" if end else "") if p)
        days = max(1, ((until or now) - (since or (now - timedelta(days=30)))).days)
        return days, since, until, label, params
    days, since = _period(request)
    return days, since, None, f"Last {days} days", f"days={days}"


def _real_money(since=None, until=None):
    """Completed deposits and withdrawals on real accounts. Moves between a client's own accounts are not money in or out."""
    q = Transaction.objects.filter(status="completed").exclude(account__kind="demo").exclude(method="internal")
    if since is not None:
        q = q.filter(reviewed_at__gte=since)
    if until is not None:
        q = q.filter(reviewed_at__lt=until)
    return q


@staff_required
def reports(request):
    """The overview: the main numbers of the period, with a door to each detailed page."""
    days, since = _period(request)
    money = {r["type"]: r for r in _real_money(since).filter(type__in=("deposit", "withdrawal")).values("type").annotate(n=Count("id"), amount=Sum("amount"))}
    deposits, withdrawals = money.get("deposit", {}), money.get("withdrawal", {})
    ctx = {"days": days, "tab": "overview", "can_money": has_role(request.user, *MONEY_ROLES)}
    ctx["kpis"] = {
        "leads": Lead.objects.filter(created_at__gte=since).count(), "new_clients": Client.objects.filter(created_at__gte=since).exclude(imported_from_mt5=True).count(),
        "deposits": deposits.get("amount") or 0, "deposit_count": deposits.get("n") or 0,
        "withdrawals": withdrawals.get("amount") or 0, "withdrawal_count": withdrawals.get("n") or 0,
        "net": (deposits.get("amount") or 0) - (withdrawals.get("amount") or 0),
        "funded": _real_money(since).filter(type="deposit").values("client").distinct().count(), "clients": Client.objects.count(),
    }
    ctx["churn"] = {
        "dormant_clients": Client.objects.filter(accounts__isnull=False).exclude(accounts__last_synced_at__gte=since).distinct().count(),
        "no_accounts": Client.objects.filter(accounts__isnull=True).count(),
    }
    return render(request, "portal/reports.html", ctx)


@staff_required
def reports_sales(request):
    """Leads: where they come from, how far they get, and how each agent does."""
    days, since = _period(request)
    ctx = {"days": days, "tab": "sales"}
    sources = []
    for r in Lead.objects.filter(created_at__gte=since).values("source").annotate(n=Count("id"), won=Count("client")).order_by("-n")[:15]:
        sources.append({"name": (r["source"] or "unknown").replace("_", " "), "n": r["n"], "won": r["won"], "rate": round(100 * r["won"] / r["n"]) if r["n"] else 0})
    ctx["sources"], ctx["lead_total"] = sources, sum(r["n"] for r in sources)
    stages = list(Stage.objects.all())
    counts = {r["stage"]: r["n"] for r in Lead.objects.values("stage").annotate(n=Count("id"))}
    total_leads = sum(counts.values()) or 1
    ctx["by_stage"] = [(s, counts.get(s.pk, 0), round(100 * counts.get(s.pk, 0) / total_leads)) for s in stages]
    ctx["stage_total"] = sum(counts.values())
    agents = defaultdict(lambda: {"leads": 0, "converted": 0, "activities": 0, "tasks_done": 0})
    for r in Lead.objects.values("owner__username").annotate(n=Count("id")):
        agents[r["owner__username"] or "unassigned"]["leads"] = r["n"]
    for r in Lead.objects.filter(client__isnull=False).values("owner__username").annotate(n=Count("id")):
        agents[r["owner__username"] or "unassigned"]["converted"] = r["n"]
    for r in Activity.objects.filter(created_at__gte=since).exclude(type="system").values("created_by__username").annotate(n=Count("id")):
        agents[r["created_by__username"] or "unassigned"]["activities"] = r["n"]
    for r in Task.objects.filter(done=True, done_at__gte=since).values("assigned_to__username").annotate(n=Count("id")):
        agents[r["assigned_to__username"] or "unassigned"]["tasks_done"] = r["n"]
    ctx["agents"] = sorted(agents.items())
    return render(request, "portal/reports_sales.html", ctx)


@staff_required
def reports_money(request):
    """Money in and out: the period, month by month, and (Owner / Finance) the biggest groups."""
    days, since, until, label, params = _money_range(request)
    ctx = {"days": days, "tab": "money", "can_money": has_role(request.user, *MONEY_ROLES), "period_label": label, "period_params": params,
           "is_today": bool(request.GET.get("today")), "gfrom": request.GET.get("gfrom", ""), "gto": request.GET.get("gto", "")}
    ctx["money"] = _real_money(since, until).values("type").annotate(n=Count("id"), amount=Sum("amount")).order_by("type")
    ctx["funded_per_month"] = (_real_money().filter(type="deposit").annotate(m=TruncMonth("reviewed_at"))
                               .values("m").annotate(clients=Count("client", distinct=True), amount=Sum("amount")).order_by("-m")[:12])
    if ctx["can_money"]:
        ctx["top_groups"] = sorted(MT5Group.objects.filter(present_in_last_import=True, mapping__kind="live"), key=lambda g: -g.equity_total)[:15]
    return render(request, "portal/reports_money.html", ctx)


@staff_required
def reports_daily(request):
    """Net deposit day by day: completed deposits less completed withdrawals on real accounts, for Today, a date range or the last N days."""
    from decimal import Decimal
    from django.db.models.functions import TruncDate
    days, since, until, label, params = _money_range(request)
    if since is None and not request.GET.get("today"):
        since = timezone.now() - timedelta(days=30)
    per_day = defaultdict(lambda: {"deposit": Decimal(0), "withdrawal": Decimal(0), "deposits": 0, "withdrawals": 0})
    rows = (_real_money(since, until).annotate(day=TruncDate("reviewed_at", tzinfo=timezone.get_current_timezone()))
            .values("day", "type").annotate(n=Count("id"), amount=Sum("amount")))
    for r in rows:
        if r["type"] in ("deposit", "withdrawal"):
            per_day[r["day"]][r["type"]] += r["amount"] or Decimal(0)
            per_day[r["day"]][r["type"] + "s"] += r["n"]
    table = [{"day": d, **v, "net": v["deposit"] - v["withdrawal"]} for d, v in sorted(per_day.items(), reverse=True)]
    totals = {k: sum((r[k] for r in table), Decimal(0)) for k in ("deposit", "withdrawal", "net")}
    totals.update({k: sum(r[k] for r in table) for k in ("deposits", "withdrawals")})
    ctx = {"days": days, "tab": "daily", "table": table, "totals": totals, "period_label": label, "period_params": params,
           "is_today": bool(request.GET.get("today")), "gfrom": request.GET.get("gfrom", ""), "gto": request.GET.get("gto", "")}
    return render(request, "portal/reports_daily.html", ctx)


@money_role_required
def money_csv(request):
    days, since, until, label, params = _money_range(request)
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="transactions_{days}d.csv"'
    w = csv.writer(resp)
    w.writerow(["requested_at", "client", "email", "login", "type", "amount", "currency", "method", "reference", "status", "mt5_deal", "reviewed_by", "reviewed_at"])
    rows = Transaction.objects.all()
    if since is not None:
        rows = rows.filter(requested_at__gte=since)
    if until is not None:
        rows = rows.filter(requested_at__lt=until)
    for t in rows.select_related("client__user", "account", "reviewed_by"):
        w.writerow(spreadsheet_row([t.requested_at.isoformat(), str(t.client), t.client.email, t.account.login, t.type, t.amount, t.currency, t.method,
                                    t.reference, t.status, t.mt5_deal or "", str(t.reviewed_by or ""), t.reviewed_at.isoformat() if t.reviewed_at else ""]))
    return resp


@staff_required
def client_accounts(request):
    """Every CRM account with deposits, withdrawals, balance, credit, equity, floating and closed P/L. Live from MT5 when asked."""
    import time as _time
    from django.db.models import Q
    live = request.GET.get("live") == "1"
    days, since = _period(request)
    accounts = (TradingAccount.objects.select_related("client__user", "group", "product")
                .filter(status="active").order_by("client__user__first_name", "login"))
    tx = Transaction.objects.filter(status="completed", account__in=accounts).values("account_id", "type").annotate(s=Sum("amount"))
    money = defaultdict(lambda: defaultdict(float))
    for r in tx:
        money[r["account_id"]][r["type"]] = float(r["s"] or 0)
    rows, error = [], ""
    now = int(_time.time())
    svc = None
    try:
        if live:
            svc = get_manager_service().__enter__()
        for a in accounts:
            has_crm_money = a.pk in money            # asked first: reading a missing key in this table would add it
            m = money[a.pk]
            row = {"account": a, "deposits": m["deposit"], "withdrawals": m["withdrawal"], "bonus": m["bonus"] + m["credit_in"] - m["credit_out"],
                   "net_deposits": m["deposit"] - m["withdrawal"], "balance": a.last_balance, "credit": a.last_credit, "equity": a.last_equity,
                   "floating": None, "closed_pnl": None, "positions": None, "synced": a.last_synced_at, "live": False,
                   "history": "CRM" if has_crm_money else "", "floating_from": ""}
            if a.last_equity is not None and a.last_balance is not None:      # equity = balance + credit + floating, so floating can be read from the last sync
                row["floating"], row["floating_from"] = round(a.last_equity - a.last_balance - (a.last_credit or 0), 2), "sync"
            if svc is not None and a.backend == svc.backend:
                try:
                    st = svc.account_state(a.login)
                    pos = svc.positions(a.login)
                    deals = [d for d in svc.deals(a.login, now - days * 86400, now + 86400) if d.action in (0, 1) and d.entry in (1, 2, 3)]
                    everything = svc.deals(a.login, 0, now + 86400)                  # the whole history: what the client really put in and took out
                    paid_in = sum(d.profit for d in everything if d.action == 2 and d.profit > 0)
                    paid_out = -sum(d.profit for d in everything if d.action == 2 and d.profit < 0)
                    row.update({"balance": st.balance, "credit": st.credit, "equity": st.equity, "floating": round(sum(p.profit for p in pos), 2), "floating_from": "live",
                                "positions": len(pos), "closed_pnl": round(sum(d.profit + d.swap + d.commission for d in deals), 2), "live": True,
                                "deposits": round(paid_in, 2), "withdrawals": round(paid_out, 2), "net_deposits": round(paid_in - paid_out, 2), "history": "MT5",
                                "bonus": round(sum(d.profit for d in everything if d.action in (3, 6)), 2)})
                    a.last_balance, a.last_equity, a.last_credit, a.last_synced_at = st.balance, st.equity, st.credit, timezone.now()
                    a.save(update_fields=["last_balance", "last_equity", "last_credit", "last_synced_at"])
                except ManagerServiceError as exc:
                    row["error"] = str(exc)
            # money result for the broker: what the client has versus what they put in
            if row["balance"] is not None and row["history"]:         # without the deposit history the result would be wrong, so none is shown
                row["client_result"] = round((row["equity"] if row["equity"] is not None else row["balance"]) - (row["credit"] or 0) - row["net_deposits"], 2)
            rows.append(row)
    except ManagerServiceError as exc:
        error = str(exc)
    finally:
        if svc is not None:
            svc.__exit__(None, None, None)
    usd_rows = [r for r in rows if (r["account"].currency or "USD").upper() == "USD" and r["account"].kind != "demo"]
    totals = {k: round(sum((r.get(k) or 0) for r in usd_rows), 2) for k in ("deposits", "withdrawals", "bonus", "net_deposits", "balance", "credit", "equity", "floating", "closed_pnl", "client_result")}
    other = sorted({(r["account"].currency or "USD").upper() for r in rows} - {"USD"})
    known = sum(1 for r in usd_rows if r["history"])
    return render(request, "portal/client_accounts.html", {"tab": "accounts", "rows": rows, "totals": totals, "live": live, "days": days, "error": error,
                                                           "other_currencies": other, "usd_count": len(usd_rows), "history_known": known, "history_unknown": len(usd_rows) - known})
