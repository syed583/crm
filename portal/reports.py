"""Reports (PRD 6.6, 6.8, 5C books): leads by source, conversion by stage, agent performance, funded per month,
deposits/withdrawals, group totals, volume per book, coverage check. CSV export for the money table."""

from __future__ import annotations

import csv
import time
from collections import defaultdict
from datetime import timedelta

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


@staff_required
def reports(request):
    days, since = _period(request)
    ctx = {"days": days}
    ctx["leads_by_source"] = Lead.objects.filter(created_at__gte=since).values("source").annotate(n=Count("id")).order_by("-n")[:15]
    stages = list(Stage.objects.all())
    counts = {r["stage"]: r["n"] for r in Lead.objects.values("stage").annotate(n=Count("id"))}
    total_leads = sum(counts.values()) or 1
    ctx["by_stage"] = [(s, counts.get(s.pk, 0), round(100 * counts.get(s.pk, 0) / total_leads)) for s in stages]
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
    ctx["funded_per_month"] = (Transaction.objects.filter(type="deposit", status="completed").exclude(account__kind="demo").annotate(m=TruncMonth("reviewed_at"))
                               .values("m").annotate(clients=Count("client", distinct=True), amount=Sum("amount")).order_by("-m")[:12])
    ctx["money"] = (Transaction.objects.filter(status="completed", reviewed_at__gte=since).exclude(account__kind="demo").values("type")
                    .annotate(n=Count("id"), amount=Sum("amount")).order_by("type"))
    ctx["churn"] = {
        "dormant_clients": Client.objects.filter(accounts__isnull=False).exclude(accounts__last_synced_at__gte=since).distinct().count(),
        "no_accounts": Client.objects.filter(accounts__isnull=True).count(),
    }
    ctx["can_money"] = has_role(request.user, *MONEY_ROLES)
    if ctx["can_money"]:
        groups = MT5Group.objects.filter(present_in_last_import=True).select_related("mapping")
        book_tot = defaultdict(lambda: {"groups": 0, "accounts": 0, "balance": 0.0, "equity": 0.0})
        for g in groups:
            m = getattr(g, "mapping", None)
            key = (m.get_book_display() if m and m.book else "Book not set")
            if m and m.kind == "coverage":
                key = "Coverage / LP"
            book_tot[key]["groups"] += 1
            book_tot[key]["accounts"] += g.account_count
            book_tot[key]["balance"] += g.balance_total
            book_tot[key]["equity"] += g.equity_total
        ctx["books"] = sorted(book_tot.items())
        ctx["coverage_groups"] = [g for g in groups if getattr(g, "mapping", None) and g.mapping.kind == "coverage"]
        ctx["top_groups"] = sorted(groups, key=lambda g: -g.equity_total)[:15]
    return render(request, "portal/reports.html", ctx)


@money_role_required
def money_csv(request):
    days, since = _period(request)
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="transactions_{days}d.csv"'
    w = csv.writer(resp)
    w.writerow(["requested_at", "client", "email", "login", "type", "amount", "currency", "method", "reference", "status", "mt5_deal", "reviewed_by", "reviewed_at"])
    for t in Transaction.objects.filter(requested_at__gte=since).select_related("client__user", "account", "reviewed_by"):
        w.writerow(spreadsheet_row([t.requested_at.isoformat(), str(t.client), t.client.email, t.account.login, t.type, t.amount, t.currency, t.method,
                                    t.reference, t.status, t.mt5_deal or "", str(t.reviewed_by or ""), t.reviewed_at.isoformat() if t.reviewed_at else ""]))
    return resp


@money_role_required
def volume_by_book(request):
    """Closed trade volume per book over the period, read live from MT5 deal history per mapped group. Can take a while."""
    days, since = _period(request)
    now = int(time.time())
    frm = now - days * 86400
    rows, error = [], ""
    mappings = GroupMapping.objects.filter(group__present_in_last_import=True).exclude(kind="coverage").select_related("group")
    try:
        with get_manager_service() as svc:
            if svc.backend != "live":
                error = "Volume by book needs the real MT5 backend."
            else:
                for m in mappings:
                    if m.group.account_count == 0:
                        continue
                    deals = svc.manager.DealRequestByGroup(m.group.name, frm, now) if hasattr(svc, "manager") else []
                    if deals in (False, None):
                        continue
                    lots = profit = 0.0
                    n = 0
                    for d in deals:
                        if int(getattr(d, "Action", 9)) in (0, 1) and int(getattr(d, "Entry", 0) or 0) in (1, 2, 3):
                            vol = float(getattr(d, "VolumeClosedExt", 0) or getattr(d, "VolumeClosed", 0) or getattr(d, "Volume", 0) or 0)
                            lots += vol / 100000000.0 if getattr(d, "VolumeClosedExt", None) else vol / 10000.0
                            profit += float(getattr(d, "Profit", 0) or 0)
                            n += 1
                    if n:
                        rows.append({"group": m.group.name, "book": m.get_book_display() or "not set", "trades": n, "lots": round(lots, 2), "client_pnl": round(profit, 2)})
    except ManagerServiceError as exc:
        error = str(exc)
    per_book = defaultdict(lambda: {"trades": 0, "lots": 0.0, "client_pnl": 0.0})
    for r in rows:
        per_book[r["book"]]["trades"] += r["trades"]
        per_book[r["book"]]["lots"] += r["lots"]
        per_book[r["book"]]["client_pnl"] += r["client_pnl"]
    return render(request, "portal/volume.html", {"days": days, "rows": rows, "per_book": sorted(per_book.items()), "error": error})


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
            m = money[a.pk]
            row = {"account": a, "deposits": m["deposit"], "withdrawals": m["withdrawal"], "bonus": m["bonus"] + m["credit_in"] - m["credit_out"],
                   "net_deposits": m["deposit"] - m["withdrawal"], "balance": a.last_balance, "credit": a.last_credit, "equity": a.last_equity,
                   "floating": None, "closed_pnl": None, "positions": None, "synced": a.last_synced_at, "live": False}
            if svc is not None and a.backend == svc.backend:
                try:
                    st = svc.account_state(a.login)
                    pos = svc.positions(a.login)
                    deals = [d for d in svc.deals(a.login, now - days * 86400, now + 86400) if d.action in (0, 1) and d.entry in (1, 2, 3)]
                    row.update({"balance": st.balance, "credit": st.credit, "equity": st.equity, "floating": round(sum(p.profit for p in pos), 2),
                                "positions": len(pos), "closed_pnl": round(sum(d.profit + d.swap + d.commission for d in deals), 2), "live": True})
                    a.last_balance, a.last_equity, a.last_credit, a.last_synced_at = st.balance, st.equity, st.credit, timezone.now()
                    a.save(update_fields=["last_balance", "last_equity", "last_credit", "last_synced_at"])
                except ManagerServiceError as exc:
                    row["error"] = str(exc)
            # money result for the broker: what the client has versus what they put in
            if row["balance"] is not None:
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
    return render(request, "portal/client_accounts.html", {"rows": rows, "totals": totals, "live": live, "days": days, "error": error,
                                                           "other_currencies": other, "usd_count": len(usd_rows)})
