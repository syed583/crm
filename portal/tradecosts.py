"""Trade costs: the real spread and slippage MT5 recorded on each trade, per symbol, with the worst fills. Read only.

The numbers come from mt5/tradecosts.py. In money they are shown only when the formula has been checked against the profit MT5 booked on
closed trades (see there). The deals of a date range are read from MT5 once and kept for five minutes.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone as dt_timezone

from django.core.cache import cache
from django.shortcuts import render
from django.utils import timezone

from core.decorators import money_role_required
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.tradecosts import aggregate

CACHE_SECONDS = 300
MAX_DAYS = 62
DEFAULT_DAYS = 7


def _day(text):
    try:
        return date.fromisoformat((text or "").strip())
    except ValueError:
        return None


def _ts(d: date, t: time) -> int:
    import calendar
    return calendar.timegm(datetime.combine(d, t, tzinfo=dt_timezone.utc).utctimetuple())


def compute(start: date, end: date, types: list[str]) -> dict:
    """The aggregate for these dates and account types, or {"error": text}."""
    from clients.views_staff import ACCOUNT_TYPES, MT5_USERS_CACHE_KEY, _mt5_users_rows
    key = f"mt5.tradecosts.{start}.{end}.{'-'.join(sorted(types))}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        rows = _mt5_users_rows()["rows"]
        logins = {r["login"] for r in rows if any(ACCOUNT_TYPES[t][1](r) for t in types)}
        with get_manager_service() as svc:
            deals = svc.deals_in_group("*", _ts(start, time.min), _ts(end, time.max), strict=True)
    except ManagerServiceError as exc:
        return {"error": str(exc)}
    out = aggregate(deals, logins, worst=10)
    out["accounts"] = len(logins)
    cache.set(key, out, CACHE_SECONDS)
    return out


@money_role_required
def trade_costs(request):
    from clients.views_staff import ACCOUNT_TYPES, REAL_BOOK_TYPES
    today = timezone.localdate()
    end = _day(request.GET.get("to")) or today
    start = _day(request.GET.get("from")) or end - timedelta(days=DEFAULT_DAYS - 1)
    if start > end:
        start, end = end, start
    if (end - start).days >= MAX_DAYS:
        start = end - timedelta(days=MAX_DAYS - 1)
    types = [t for t in dict.fromkeys(request.GET.getlist("type")) if t in ACCOUNT_TYPES]
    if "real" in types:
        types += [b for b in REAL_BOOK_TYPES if b not in types]
    elif types and all(b in types for b in REAL_BOOK_TYPES):
        types.insert(0, "real")
    types = types or ["real"] + list(REAL_BOOK_TYPES)
    data = compute(start, end, types)
    for w in data.get("worst", []):
        w["when"] = datetime.fromtimestamp(w["time"], tz=dt_timezone.utc)
    return render(request, "portal/trade_costs.html", {
        "data": data, "start": start, "end": end, "types": types, "type_choices": [(k, label) for k, (label, _) in ACCOUNT_TYPES.items()],
        "trusted": data.get("money_trusted"), "max_days": MAX_DAYS})
