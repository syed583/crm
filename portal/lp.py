"""The LP page: the closing of the coverage accounts for the days you pick (one day or a range). Read only. The reading is in mt5/coverage_eod.py."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from clients.models import log
from core.decorators import money_role_required
from mt5 import abook_days, abook_sheet, coverage_eod, lp_statement, primexm_page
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
                                                  "by_lp": coverage_eod.by_lp(res["rows"]), "each_day": each_day, "readings": coverage_eod.reading_status(),
                                                  "ab": _abook_context(end, res["rows"] if start == end else None), "back": "lp"})


def _abook_context(day, rows=None):
    """Everything the A-book sheet block shows for one server day (the sheet page and the LP page use it). rows: the coverage rows of that one day, when known."""
    res = None
    if rows is None:
        res = coverage_eod.period_figures(day, day, ask_collector=True)
        rows = res["rows"]
    b2b = primexm_page.lp_row(day, day)
    lp = abook_sheet.lp_side(day, rows, b2b)
    client_error = ""
    try:
        reading = abook_sheet.client_for(day)
    except Exception as exc:                          # the MT5 server could not be read just now: say so, the LP side still shows
        reading, client_error = None, f"The MT5 server could not be read just now ({type(exc).__name__}). Refresh in a minute."
    clients = abook_sheet.client_side(reading)
    net = abook_sheet.net_profit(lp, clients)
    info = abook_sheet.pending_info(day)
    pending = info["amount"]
    record = abook_days.record_for(day) if day < timezone.localdate() else None
    return {"day": day, "pending_info": info, "record": record,
            "record_at": datetime.fromtimestamp(record["saved_at"], tz=dt_timezone.utc) if record else None, "lp": lp, "stated": abook_sheet.inputs_for(day), "lp_labels": [l for l, _ in abook_sheet.LP_ROWS], "clients": clients, "client_error": client_error, "net": net, "net_reason": abook_sheet.net_reason(lp, clients), "pending": pending, "company": abook_sheet.company_pl(net, pending),
            "groups": abook_sheet.parse_groups(os.environ.get("COVERAGE_CLIENT_GROUPS")), "res": res}


@money_role_required
def lp_abook(request):
    """The A-book sheet of the team (client side and LP side, net profit, company P/L) for one server day, made by the CRM. The only thing entered is the pending
    withdrawal figure of the day, which the CRM cannot know."""
    today = timezone.localdate()
    if request.method == "POST" and request.POST.get("kind") == "lp":
        day = min(_date(request.POST.get("day"), today), today)
        invest, credit, bad = {}, {}, False
        for label, _ in abook_sheet.LP_ROWS:
            for prefix, target in (("inv_", invest), ("cr_", credit)):
                text = (request.POST.get(prefix + label) or "").replace(",", "").strip()
                if not text:
                    continue
                try:
                    value = float(text)
                    if value < 0 or value != value or value > 1e12:
                        raise ValueError
                    target[label] = value
                except ValueError:
                    bad = True
        if bad:
            messages.error(request, "Investment and credit must be numbers of 0 or more (or empty). Nothing was saved.")
        else:
            abook_sheet.save_inputs(day, invest, credit, by=request.user.get_username())
            log("abook_lp_inputs_saved", actor=request.user, request=request, detail=f"{day}: investment {invest}, credit {credit}")
            abook_days.refresh_if_kept(day)
            messages.success(request, f"Investment and credit of {day.day} {day:%b %Y} saved (they carry on to the next days until changed).")
        return redirect(f"{reverse('lp_abook')}?day={day.isoformat()}")
    if request.method == "POST":
        day = min(_date(request.POST.get("day"), today), today)
        text = (request.POST.get("pending") or "").replace(",", "").strip()
        try:
            amount = None if not text else float(text)
            if amount is not None and (amount < 0 or amount != amount or amount > 1e12):
                raise ValueError
        except ValueError:
            messages.error(request, "The pending withdrawal must be a number of 0 or more (or empty to clear it).")
            amount, bad = None, True
        else:
            bad = False
            abook_sheet.save_pending(day, amount, by=request.user.get_username())
            log("abook_pending_saved", actor=request.user, request=request, detail=f"{day}: pending withdrawal {'cleared' if amount is None else f'{amount:.2f}'}")
            messages.success(request, f"Pending withdrawal of {day.day} {day:%b %Y} {'cleared' if amount is None else 'saved'}.")
        if request.POST.get("back") == "lp":
            return redirect(f"{reverse('lp_eod')}?from={day.isoformat()}&to={day.isoformat()}")
        return redirect(f"{reverse('lp_abook')}?day={day.isoformat()}")
    day = min(_date(request.GET.get("day"), today - timedelta(days=1)), today)
    ctx = _abook_context(day)
    return render(request, "portal/lp_abook_sheet.html", {**ctx, "today": today, "back": "abook", "prev": day - timedelta(days=1), "next": day + timedelta(days=1) if day < today else None})


@money_role_required
def lp_abook_history(request):
    """The A-book day by day: the kept record of each finished day (net profit, pending withdrawal, company P/L), newest first; a click opens the sheet of that day."""
    try:
        n = max(1, min(int(request.GET.get("n", 14)), 90))
    except ValueError:
        n = 14
    return render(request, "portal/lp_abook_history.html", {**abook_days.history(n, timezone.localdate()), "n": n})


@money_role_required
def lp_abook_check(request):
    """The check of one kept day: the record against a fresh reading of MT5 (read only; the page of the day links here because it reads MT5 again)."""
    today = timezone.localdate()
    day = min(_date(request.GET.get("day"), today - timedelta(days=1)), today)
    rec = abook_days.record_for(day)
    rows = abook_days.check_record(rec, abook_days.sheet_for(day, fresh_clients=True)) if rec else []
    return render(request, "portal/lp_abook_check.html", {"day": day, "rec": rec, "rows": rows, "red": sum(1 for r in rows if r["red"]), "over": abook_days.RED_OVER})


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
