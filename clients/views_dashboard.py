"""The client Dashboard's figures: today's result and the balance history for the chart (the live numbers come from clients.views_client.accounts_live_json)."""

from __future__ import annotations

import time

from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone

from mt5.manager_service import ManagerServiceError, get_manager_service

from .decorators import client_required

RANGES = {"1d": 1, "1w": 7, "1m": 30, "1y": 365, "all": 730}      # "all" is the last two years: that is as far back as the page reads deals
MONEY_ACTIONS = (0, 1, 2, 4, 5, 7)        # buy, sell, balance, charge, correction, commission: the deals that move the balance (credit and bonus move the credit)
TRADE_ACTIONS = (0, 1)


def _delta(d) -> float:
    return d.profit + d.swap + d.commission


def _points(range_key: str, now: int) -> list[int]:
    """The moments the chart is drawn at: hourly for a day, otherwise one a day (the last one is "now")."""
    days = RANGES[range_key]
    if days == 1:
        step, count = 3600, 24
    else:
        step, count = 86400, min(days, 365)
        if days > 365:
            step, count = 86400 * 3, 244          # two years in three-day steps
    return [now - step * i for i in range(count, -1, -1)]


def series_for(balances: dict[int, float], deals: dict[int, list], stamps: list[int]) -> list[float]:
    """Total balance of the given accounts at each moment: today's balance with the later deals taken back."""
    out = []
    for t in stamps:
        total = 0.0
        for login, now_balance in balances.items():
            after = sum(_delta(d) for d in deals.get(login, []) if d.action in MONEY_ACTIONS and d.time > t)
            total += now_balance - after
        out.append(round(total, 2))
    return out


@client_required
def events_page(request):
    """The economic calendar (TradingView's own widget, loaded by the browser from TradingView)."""
    return render(request, "clients/events.html")


@client_required
def dashboard_json(request):
    client = request.client
    kind = "demo" if request.GET.get("kind") == "demo" else "real"
    range_key = request.GET.get("range") if request.GET.get("range") in RANGES else "1w"
    cache_key = f"dash.{client.pk}.{kind}.{range_key}"
    hit = cache.get(cache_key)
    if hit is not None:
        return JsonResponse(hit)
    accounts = list(client.accounts.filter(status="active"))
    counts = {"real": sum(1 for a in accounts if a.kind != "demo"), "demo": sum(1 for a in accounts if a.kind == "demo")}
    wanted = [a for a in accounts if (a.kind == "demo") == (kind == "demo")]
    out = {"kind": kind, "range": range_key, "counts": counts, "today": 0.0, "today_pct": None, "series": [], "error": ""}
    if wanted:
        now = int(time.time())
        local_midnight = int(timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        stamps = _points(range_key, now)
        start = min(stamps[0], local_midnight) - 3600
        try:
            with get_manager_service() as svc:
                states = svc.account_states([a.login for a in wanted if a.backend == svc.backend])
                balances = {a.login: states[a.login].balance for a in wanted if a.login in states}
                deals = {login: svc.deals(login, start, now + 86400) for login in balances}
        except ManagerServiceError as exc:
            out["error"] = str(exc)
            balances, deals, stamps = {}, {}, []
        if balances:
            today = round(sum(_delta(d) for ds in deals.values() for d in ds if d.action in TRADE_ACTIONS and d.time >= local_midnight), 2)
            balance_now = sum(balances.values())
            out["today"] = today
            out["today_pct"] = round(100.0 * today / (balance_now - today), 2) if balance_now - today > 0 else None
            values = series_for(balances, deals, stamps)
            out["series"] = [[t, v] for t, v in zip(stamps, values)]
    cache.set(cache_key, out, 15)
    return JsonResponse(out)
