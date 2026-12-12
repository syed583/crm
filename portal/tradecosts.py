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


def compute(start: date, end: date, types: list[str], *, fresh: bool = False, groups: list[str] | None = None) -> dict:
    """The aggregate for these dates and account types, or {"error": text}. `groups` are the ticked groups: exact names, or "~text" for every
    group whose name contains the text; none ticked means every group. fresh reads MT5 again instead of using the five-minute copy."""
    import hashlib
    from clients.views_staff import ACCOUNT_TYPES, MT5_USERS_CACHE_KEY, _mt5_users_rows
    tokens = list(dict.fromkeys(g.strip() for g in (groups or []) if g and g.strip()))
    key = f"mt5.tradecosts.{start}.{end}.{'-'.join(sorted(types))}.{hashlib.md5(chr(10).join(sorted(tokens)).encode()).hexdigest()}"
    cached = None if fresh else cache.get(key)
    if cached is not None:
        return cached
    try:
        if fresh:
            cache.delete(MT5_USERS_CACHE_KEY)
        rows = _mt5_users_rows()["rows"]
        of_types = [r for r in rows if any(ACCOUNT_TYPES[t][1](r) for t in types)]
        counts: dict[str, int] = {}
        for r in of_types:
            counts[r["group"]] = counts.get(r["group"], 0) + 1
        from mt5.models import GroupMapping
        mapped_book: dict[str, str] = {}
        for m in GroupMapping.objects.filter(group__present_in_last_import=True).select_related("group"):      # every group on the server,
            pseudo = {"group": m.group.name, "kind": m.kind, "book": m.book}                                   # also those with no accounts now
            if any(ACCOUNT_TYPES[t][1](pseudo) for t in types):
                counts.setdefault(m.group.name, 0)
                mapped_book[m.group.name] = "demo" if m.kind == "demo" else (m.book or "unset")
        group_choices = sorted(counts.items())                # every group of the ticked account types, with its accounts (0 when empty)
        names: set[str] = set()                                # the ticked groups: exact names, and "~MX" = every group whose name contains MX
        for tok in tokens:
            if tok.startswith("~"):
                pat = tok[1:].strip().lower()
                if pat:
                    names.update(g for g in counts if pat in g.lower())
            elif tok in counts:
                names.add(tok)
        pattern = tokens[0][1:].strip() if (len(tokens) == 1 and tokens[0].startswith("~") and names) else ""
        matching = sorted(names)
        chosen = [r for r in of_types if r["group"] in names] if names else of_types
        logins = {r["login"] for r in chosen}
        book_key = lambda r: "demo" if ACCOUNT_TYPES["demo"][1](r) else (r["book"] or "unset")      # noqa: E731
        book_of = {r["login"]: book_key(r) for r in chosen}
        with get_manager_service() as svc:
            deals = svc.deals_in_group("*", _ts(start, time.min), _ts(end, time.max), strict=True)
    except ManagerServiceError as exc:
        return {"error": str(exc)}
    out = aggregate(deals, logins, worst=10, book_of=book_of, group_of={r["login"]: r["group"] for r in chosen})
    out["accounts"] = len(logins)
    out["group_choices"] = group_choices
    out["selected"] = matching                               # every ticked group that exists (empty = all groups)
    out["group"] = matching[0] if (len(matching) == 1 and not pattern) else ""
    out["group_pattern"] = pattern
    out["group_matches"] = len(matching)
    mine_by_group: dict[str, list] = {}
    for r in chosen:
        mine_by_group.setdefault(r["group"], []).append(r)
    for g in out["groups"]:                                  # the group's book and its open trades now
        mine = mine_by_group.get(g["group"], [])
        g["accounts"] = len(mine)
        g["book"] = book_key(mine[0]) if mine else ""
        g["floating"] = sum(r["profit"] or 0 for r in mine)
        g["positions"] = sum(r.get("positions") or 0 for r in mine)
    for name in matching:                                    # a ticked group with no accounts at all still gets its row
        mine_by_group.setdefault(name, [])
    shown = {g["group"] for g in out["groups"]}              # a group whose accounts did not trade still has a row (zeros)
    for name, mine in mine_by_group.items():
        if name not in shown:
            out["groups"].append({"group": name, "deals": 0, "closing": 0, "gross": 0.0, "swap": 0.0, "commission": 0.0, "fees": 0.0, "net": 0.0,
                                  "hedged": 0, "lp_usd": 0.0, "accounts": len(mine), "book": book_key(mine[0]) if mine else mapped_book.get(name, ""),
                                  "floating": sum(r["profit"] or 0 for r in mine),
                                  "positions": sum(r.get("positions") or 0 for r in mine)})
    for b in out["books"]:                                   # open trades now, as MT5 counts them: equity - balance - credit of each account
        mine = [r for r in chosen if book_key(r) == b["book"]]
        b["accounts"] = len(mine)
        b["floating"] = sum(r["profit"] or 0 for r in mine)
        b["positions"] = sum(r.get("positions") or 0 for r in mine)
    out["read_at"] = timezone.now()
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
    data = compute(start, end, types, fresh=request.GET.get("refresh") == "1", groups=request.GET.getlist("group"))
    group = data.get("group", "")                          # a group that is not among the ticked types is dropped
    for w in data.get("worst", []):
        w["when"] = datetime.fromtimestamp(w["time"], tz=dt_timezone.utc)
    return render(request, "portal/trade_costs.html", {
        "data": data, "start": start, "end": end, "types": types, "type_choices": [(k, label) for k, (label, _) in ACCOUNT_TYPES.items()],
        "trusted": data.get("money_trusted"), "max_days": MAX_DAYS, "group": group, "group_choices": data.get("group_choices", []),
        "group_pattern": data.get("group_pattern", ""), "group_matches": data.get("group_matches", 0), "group_accounts": data.get("accounts", 0),
        "selected": data.get("selected", [])})
