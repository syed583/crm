"""The A-book / B-book settlement sheet, for the people who do settlements.

For the days picked, each account's balance is tallied (opening + deposits - withdrawals + closed P/L + other = closing, the same figures as
All MT5 accounts) and its closed P/L is divided by the A-book percentage typed for it; the rest is B-book. A saved sheet keeps the figures as
they were, and the next one starts the day after it, so no day is counted twice. It is a report: no money is moved.
"""

from __future__ import annotations

import csv
import re
import time as clock
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.locks import only_one
from core.parsing import spreadsheet_row
from mt5.manager_service import ManagerServiceError
from mt5.period import MAX_DAYS, balance_statement, blank, changes_after, figures

from .models import BookSheet, ServerOperation, log
from .settlement import RECORDS, settlement_required
from .services import AccountRuleError

# the money columns of a sheet, in order: key and heading
MONEY = (("opening", "Start balance"), ("deposits", "Deposits"), ("withdrawals", "Withdrawals"), ("settled", "of which settlements (CR - DR)"),
         ("pl", "Closed P/L"), ("other", "Other"), ("closing", "End balance"))
SPLIT = (("a_part", "A-book P/L"), ("b_part", "B-book P/L"))


def _day(text):
    try:
        return date.fromisoformat((text or "").strip())
    except ValueError:
        return None


def _server_day(server_now) -> date:
    """Today on MT5's clock (the day deal times are written in)."""
    return datetime.fromtimestamp(server_now or clock.time(), tz=dt_timezone.utc).date()


def _percent(text: str):
    """0 to 100 with up to two decimals, or None for an empty box."""
    text = (text or "").strip().replace("%", "")
    if not text:
        return None
    try:
        value = Decimal(text).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise AccountRuleError(f"'{text[:20]}' is not a percentage. Write a number from 0 to 100.")
    if not value.is_finite() or not 0 <= value <= 100:
        raise AccountRuleError("A percentage is from 0 to 100.")
    return value


def split(pl: float, a_pct: Decimal) -> tuple[float, float]:
    """(A-book part, B-book part) of a P/L. The two always add up to it, to the cent."""
    whole = Decimal(str(round(pl, 2)))
    a = (whole * a_pct / 100).quantize(Decimal("0.01"))
    return float(a), float(whole - a)


def account_rows(start: date, end: date, *, words=(), logins=(), fresh: bool = False) -> list[dict]:
    """The balance tally of the real USD accounts whose number is in logins or whose group name contains one of words (both empty: all)."""
    from django.core.cache import cache
    from .views_staff import MT5_USERS_CACHE_KEY, _is_real, _mt5_users_rows
    if fresh:
        cache.delete(MT5_USERS_CACHE_KEY)
    data = _mt5_users_rows()
    until = data.get("server_now")
    if end >= _server_day(until):
        raise AccountRuleError("Pick a last day that is over (yesterday or earlier on MT5's clock), so the figures cannot change afterwards.")
    rows = [r for r in data["rows"] if _is_real(r) and r["currency"] == "USD"]
    if words or logins:
        rows = [r for r in rows if r["login"] in logins or any(w in r["group"].lower() for w in words)]
    found, error = figures(start, end, until=until)
    after_end, err1 = changes_after(end, until)
    after_open, err2 = changes_after(start - timedelta(days=1), until)
    if error or err1 or err2:
        raise AccountRuleError(f"MT5 could not be read: {error or err1 or err2}")
    offset = (until - clock.time()) if until else 0            # MT5's clock against ours, to put each settlement on its MT5 day
    settled: dict[int, float] = {}
    for op in ServerOperation.objects.filter(action__in=RECORDS, ok=True, at__date__gte=start - timedelta(days=1), at__date__lte=end + timedelta(days=1)):
        if start <= datetime.fromtimestamp(op.at.timestamp() + offset, tz=dt_timezone.utc).date() <= end:
            settled[op.login] = settled.get(op.login, 0.0) + float(op.amount) * (1 if RECORDS[op.action] == "CR" else -1)
    day_start = datetime.combine(start, time.min, tzinfo=dt_timezone.utc)
    day_end = datetime.combine(end, time.max, tzinfo=dt_timezone.utc)
    zero = {"balance": 0.0, "credit": 0.0}
    out = []
    for r in rows:
        f = found.get(r["login"], blank())
        tally = balance_statement(r["balance"], r["registration"], after_end.get(r["login"], zero)["balance"],
                                  after_open.get(r["login"], zero)["balance"], f, day_start, day_end)
        if tally is None:
            continue
        opening, closing, other = tally
        out.append({"login": r["login"], "name": r["client"].full_name if r["client"] else r["name"], "group": r["group"], "opening": opening,
                    "deposits": round(f["deposits"], 2), "withdrawals": round(f["withdrawals"], 2), "settled": round(settled.get(r["login"], 0.0), 2),
                    "pl": round(f["pl"], 2), "other": other, "closing": closing})
    out.sort(key=lambda x: (x["group"], x["login"]))
    return out


def totals_of(rows: list[dict]) -> dict:
    out = {key: round(sum(r.get(key) or 0 for r in rows), 2) for key, _ in MONEY + SPLIT}
    out["we_have"] = round(-out["b_part"], 2)                  # B-book: what the clients lost is the broker's
    out["accounts"] = len(rows)
    return out


def _live_sheets():
    return BookSheet.objects.filter(cancelled_at__isnull=True)


def _last_percents() -> dict[int, str]:
    """The A-book % each account had on the newest saved sheet it is on."""
    out: dict[int, str] = {}
    for sheet in _live_sheets().order_by("-end", "-at")[:100]:
        for r in sheet.rows:
            out.setdefault(r["login"], f"{r['a_pct']:g}")
    return out


def save_sheet(start: date, end: date, percents: dict[int, Decimal], *, reference: str, actor, request=None) -> BookSheet:
    """Read MT5 again for the chosen accounts, split their P/L and keep the sheet. Refuses a day already on a saved sheet for an account."""
    if not percents:
        raise AccountRuleError("Write the A-book % for at least one account (0 for all B-book).")
    with only_one("booksheet"):
        for sheet in _live_sheets().filter(start__lte=end, end__gte=start):
            again = sorted({r["login"] for r in sheet.rows} & set(percents))
            if again:
                raise AccountRuleError(f"Not saved: {len(again)} account(s) are already on sheet #{sheet.pk} ({sheet.start:%d %b} to {sheet.end:%d %b %Y}), "
                                       f"for example {again[0]}. Start after it, or cancel that sheet first.")
        rows = account_rows(start, end, logins=set(percents), fresh=True)
        missing = sorted(set(percents) - {r["login"] for r in rows})
        if missing:
            raise AccountRuleError(f"Not saved: account {missing[0]} is not a real USD account that existed in these days.")
        for r in rows:
            a_pct = percents[r["login"]]
            r["a_pct"], r["b_pct"] = float(a_pct), float(100 - a_pct)
            r["a_part"], r["b_part"] = split(r["pl"], a_pct)
        sheet = BookSheet.objects.create(start=start, end=end, rows=rows, reference=" ".join(reference.split())[:80], actor=actor)
    log("book_sheet_saved", actor=actor, request=request, detail=f"#{sheet.pk} {start} to {end}, {len(rows)} account(s)")
    return sheet


@settlement_required
def book_sheet(request):
    params = request.POST if request.method == "POST" else request.GET
    yesterday = _server_day(None) - timedelta(days=1)          # MT5 deal days are not ours; account_rows checks its clock
    last = _live_sheets().order_by("-end").first()
    end = _day(params.get("to")) or yesterday
    start = _day(params.get("from")) or (last.end + timedelta(days=1) if last else end.replace(day=1))
    start = min(start, end)
    if (end - start).days >= MAX_DAYS:
        start = end - timedelta(days=MAX_DAYS - 1)

    if request.method == "POST":
        try:
            percents = {}
            for name, value in request.POST.items():
                if name.startswith("a_") and name[2:].isdigit() and (pct := _percent(value)) is not None:
                    percents[int(name[2:])] = pct
            sheet = save_sheet(start, end, percents, reference=request.POST.get("reference", ""), actor=request.user, request=request)
            messages.success(request, f"Sheet #{sheet.pk} saved.")
            return redirect("book_sheet_saved", pk=sheet.pk)
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
            return redirect(request.get_full_path())

    group = " ".join((params.get("group") or "").split())
    numbers = params.get("accounts") or ""
    words = [w.strip().lower() for w in group.split(",") if w.strip()]
    logins = {int(n) for n in re.findall(r"\d+", numbers)}
    rows, error = None, ""
    if params.get("show"):
        try:
            rows = account_rows(start, end, words=words, logins=logins)
        except (AccountRuleError, ManagerServiceError) as exc:
            error = str(exc)
    if rows:
        before = _last_percents()
        for r in rows:
            r["a_pct"] = before.get(r["login"], "")
    saved = [{"sheet": s, "totals": totals_of(s.rows)} for s in BookSheet.objects.select_related("actor", "cancelled_by")[:50]]
    return render(request, "staff/book_sheet.html", {
        "start": start, "end": end, "group": group, "accounts": numbers, "rows": rows, "totals": totals_of(rows) if rows else None,
        "error": error, "saved": saved, "last": last})


def _csv(sheet: BookSheet) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="ab-book-sheet-{sheet.pk}-{sheet.start}_to_{sheet.end}.csv"'
    response.write("﻿")                                    # so Excel reads names in any language correctly
    w = csv.writer(response)
    w.writerow(["Login", "Name", "MT5 group"] + [head for _, head in MONEY] + ["A-book %", "B-book %"] + [head for _, head in SPLIT])
    for r in sheet.rows:
        w.writerow(spreadsheet_row([r["login"], r["name"], r["group"]] + [r[k] for k, _ in MONEY] + [r["a_pct"], r["b_pct"]] + [r[k] for k, _ in SPLIT]))
    t = totals_of(sheet.rows)
    w.writerow(["TOTAL", f"{t['accounts']} account(s)", ""] + [t[k] for k, _ in MONEY] + ["", ""] + [t[k] for k, _ in SPLIT])
    w.writerow([])
    for key, value in (("Sheet", f"#{sheet.pk} {sheet.reference}".strip()), ("Dates", f"{sheet.start} to {sheet.end} (MT5 server days)"),
                       ("B-book: we have", t["we_have"]), ("Made by admin", f"#{sheet.actor_id}" if sheet.actor_id else ""),
                       ("Saved", sheet.at.strftime("%Y-%m-%d %H:%M UTC")), ("Cancelled", "yes" if sheet.cancelled_at else "no")):
        w.writerow(spreadsheet_row([key, value]))
    return response


@settlement_required
def saved_sheet(request, pk: int):
    sheet = get_object_or_404(BookSheet.objects.select_related("actor", "cancelled_by"), pk=pk)
    if request.method == "POST":
        if request.POST.get("do") == "cancel" and not sheet.cancelled_at:
            sheet.cancelled_at, sheet.cancelled_by = timezone.now(), request.user
            sheet.save(update_fields=["cancelled_at", "cancelled_by"])
            log("book_sheet_cancelled", actor=request.user, request=request, detail=f"#{sheet.pk} {sheet.start} to {sheet.end}")
            messages.success(request, f"Sheet #{sheet.pk} is cancelled. Its days can be settled again.")
        return redirect("book_sheet_saved", pk=sheet.pk)
    if request.GET.get("csv"):
        log("book_sheet_exported", actor=request.user, request=request, detail=f"#{sheet.pk}")
        return _csv(sheet)
    return render(request, "staff/book_sheet_saved.html", {"sheet": sheet, "rows": sheet.rows, "totals": totals_of(sheet.rows)})
