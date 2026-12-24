"""The LP page: the closing of the coverage accounts for the days you pick (one day or a range). Read only. The reading is in mt5/coverage_eod.py."""

from __future__ import annotations

import os
from datetime import date, timedelta

from django.shortcuts import redirect, render
from django.utils import timezone

from core.decorators import money_role_required
from mt5 import abook_sheet, coverage_eod, lp_statement, primexm_page
from mt5.models import LPSnapshot


def _date(text, default):
    try:
        return date.fromisoformat(text or "")
    except ValueError:
        return default


def client_net_equity():
    """Equity less credit of the clients' live MT5 accounts (USD), from the figures the CRM kept at each account's last sync with MT5."""
    from django.db.models import Max, Min, Sum
    from clients.models import TradingAccount
    live = TradingAccount.objects.filter(kind="live", status="active")
    usd = live.filter(currency="USD", last_equity__isnull=False)
    sums = usd.aggregate(equity=Sum("last_equity"), credit=Sum("last_credit"), oldest=Min("last_synced_at"), newest=Max("last_synced_at"))
    equity, credit = round(sums["equity"] or 0.0, 2), round(sums["credit"] or 0.0, 2)
    return {"equity": equity, "credit": credit, "net": round(equity - credit, 2), "accounts": usd.count(), "never_synced": live.filter(last_equity__isnull=True).count(),
            "other_currency": live.exclude(currency="USD").count(), "oldest": sums["oldest"], "newest": sums["newest"]}


@money_role_required
def lp_eod(request):
    today = timezone.localdate()
    get = request.GET
    end = _date(get.get("to") or get.get("day"), today)
    start = _date(get.get("from") or get.get("day"), end)
    error = ""
    if end > today:
        end = today
    if start > end:
        start, end, error = end, start, "The first date was after the last one: the two were swapped."
    if (end - start).days >= coverage_eod.MAX_DAYS:
        start, error = end - timedelta(days=coverage_eod.MAX_DAYS - 1), f"At most {coverage_eod.MAX_DAYS} days at a time: the range starts later than you asked."
    res = coverage_eod.period_figures(start, end, refresh=get.get("refresh") == "1", ask_collector=True)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    each_day = None
    if 2 <= len(days) <= 7:                       # a few days: the equity of every LP at the end of each, side by side (one reading per day, kept like any other)
        each_day = coverage_eod.per_day(days, {d: coverage_eod.period_figures(d, d, refresh=get.get("refresh") == "1", ask_collector=True)["rows"] for d in days})
    quick = [("Today", today, today), ("Last 7 days", today - timedelta(days=6), today), ("This month", today.replace(day=1), today),
             ("Since 1 Sep", date(today.year if today.month >= 9 else today.year - 1, 9, 1), today)]
    return render(request, "portal/lp_eod.html", {"res": res, "day": end, "start": start, "end": end, "today": today, "range_error": error, "quick": quick, "clients": client_net_equity(),
                                                  "by_lp": coverage_eod.by_lp(res["rows"]), "each_day": each_day})


@money_role_required
def lp_abook(request):
    """The A-book sheet of the team (client side and LP side, net profit) for one server day, made by the CRM. Read only; the figures are the kept ones."""
    today = timezone.localdate()
    day = min(_date(request.GET.get("day"), today - timedelta(days=1)), today)
    res = coverage_eod.period_figures(day, day, ask_collector=True)
    b2b = primexm_page.lp_row(day, day)
    lp = abook_sheet.lp_side(day, res["rows"], b2b)
    client_error = ""
    try:
        reading = abook_sheet.client_for(day)
    except Exception as exc:                          # the MT5 server could not be read just now: say so, the LP side still shows
        reading, client_error = None, f"The MT5 server could not be read just now ({type(exc).__name__}). Refresh in a minute."
    clients = abook_sheet.client_side(reading)
    return render(request, "portal/lp_abook_sheet.html", {"day": day, "today": today, "lp": lp, "clients": clients, "client_error": client_error, "net": abook_sheet.net_profit(lp, clients), "res": res,
                                                    "prev": day - timedelta(days=1), "next": day + timedelta(days=1) if day < today else None,
                                                    "groups": abook_sheet.parse_groups(os.environ.get("COVERAGE_CLIENT_GROUPS"))})


def _range(get, today):
    """From/To of the statement page: server days, not after today, at most MAX_DAYS. Returns (start, end, note)."""
    end = min(_date(get.get("to"), today), today)
    start = _date(get.get("from"), end - timedelta(days=6))
    note = ""
    if start > end:
        start, end, note = end, start, "The first date was after the last one: the two were swapped."
    if (end - start).days >= lp_statement.MAX_DAYS:
        start, note = end - timedelta(days=lp_statement.MAX_DAYS - 1), f"At most {lp_statement.MAX_DAYS} days at a time: the range starts later than you asked."
    return start, end, note


@money_role_required
def lp_statement_page(request):
    """What we owe each LP and what each LP owes us, for the dates picked, from the deals stored in one snapshot. Reading the page never starts MT5: pressing
    the button only asks the collector for a new snapshot; the figures change only when a new snapshot has been taken."""
    today = timezone.localdate()
    start, end, note = _range(request.POST if request.method == "POST" else request.GET, today)
    dates = f"from={start:%Y-%m-%d}&to={end:%Y-%m-%d}"
    if request.method == "POST":
        lp_statement.request(start, end)
        return redirect(f"{request.path}?{dates}&asked=1")
    snap = None
    picked = request.GET.get("snapshot", "")
    if picked.isdigit():
        snap = LPSnapshot.objects.filter(pk=int(picked), start=start, end=end, status=LPSnapshot.DONE).first()
    snap = snap or lp_statement.latest(start, end)
    stmt = lp_statement.statement(snap) if snap else None
    compare = None
    if stmt:
        try:
            old = coverage_eod.period_figures(start, end, ask_collector=True, saved_only=True)
        except Exception:
            old = None
        compare = lp_statement.compare_old(stmt, old)
    history = list(LPSnapshot.objects.filter(start=start, end=end, status=LPSnapshot.DONE).order_by("-taken_at", "-id")[:10])
    quick = [("Last 7 days", today - timedelta(days=6), today), ("This month", today.replace(day=1), today),
             ("Since 1 Sep", date(today.year if today.month >= 9 else today.year - 1, 9, 1), today)]
    return render(request, "portal/lp_statement.html", {"start": start, "end": end, "today": today, "range_note": note, "stmt": stmt, "snap": snap, "compare": compare,
                                                       "waiting": lp_statement.waiting(start, end), "asked": request.GET.get("asked") == "1", "history": history, "quick": quick,
                                                       "primexm": primexm_page.context()})
