"""The LP page: end of day (EOD) of the coverage accounts for the day you pick. Read only. The reading is in mt5/coverage_eod.py."""

from __future__ import annotations

from datetime import date

from django.shortcuts import render
from django.utils import timezone

from core.decorators import money_role_required
from mt5 import coverage_eod


@money_role_required
def lp_eod(request):
    try:
        day = date.fromisoformat(request.GET.get("day", ""))
    except ValueError:
        day = timezone.localdate()
    res = coverage_eod.day_figures(day, refresh=request.GET.get("refresh") == "1")
    return render(request, "portal/lp_eod.html", {"res": res, "day": day, "today": timezone.localdate()})
