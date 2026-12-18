"""The LP page: the closing of the coverage accounts for the days you pick (one day or a range). Read only. The reading is in mt5/coverage_eod.py."""

from __future__ import annotations

from datetime import date, timedelta

from django.shortcuts import render
from django.utils import timezone

from core.decorators import money_role_required
from mt5 import coverage_eod


def _date(text, default):
    try:
        return date.fromisoformat(text or "")
    except ValueError:
        return default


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
    quick = [("Today", today, today), ("Last 7 days", today - timedelta(days=6), today), ("This month", today.replace(day=1), today),
             ("Since 1 Sep", date(today.year if today.month >= 9 else today.year - 1, 9, 1), today)]
    return render(request, "portal/lp_eod.html", {"res": res, "day": end, "start": start, "end": end, "today": today, "range_error": error, "quick": quick})
