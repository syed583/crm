"""The Settlement page's group box: pick an MT5 group and some dates and see, read only,

- the split saved for the group (client / partner %, A-book % passed to the liquidity provider, B-book % that stays with us) and where it comes from,
- the money of those dates divided with it: client result, client / partner part, passed to the A-book (LP), our B-book amount,
- the last withdrawals (DR) made on accounts of the group with the A-book % typed for each.

It reads the same figures, with the same functions, as the B-book split table on All MT5 accounts, so the numbers are the same. Nothing is written.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone as dt_timezone
from decimal import Decimal

from django.db.models import Sum

from . import mt5_books
from .models import ServerOperation

LAST_SHOWN = 8
MOST_LISTED = 3000
MOST_DAYS = 366


def _account_counts() -> dict | None:
    """{group name in lower case: how many MT5 accounts it holds}, or None when MT5 cannot be read now (the picker then shows no counts)."""
    from mt5.manager_service import ManagerServiceError
    from .views_staff import _mt5_users_rows
    try:
        rows = _mt5_users_rows()["rows"]
    except ManagerServiceError:
        return None
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["group"].lower()] = counts.get(r["group"].lower(), 0) + 1
    return counts


def group_choices() -> list[dict]:
    """The MT5 groups of real accounts a desk person can pick, with their book as set on Group mapping and how many accounts each holds (None when
    it cannot be read). Groups with accounts come first."""
    from mt5.models import GroupMapping
    counts = _account_counts()
    out = []
    for m in GroupMapping.objects.filter(kind="live").select_related("group").order_by("group__name"):
        out.append({"name": m.group.name, "book": {"A": "A-book", "B": "B-book", "mixed": "mixed A/B"}.get(m.book, "book not set"),
                    "accounts": None if counts is None else counts.get(m.group.name.lower(), 0)})
    return out


def period_figures(start: date, end: date) -> tuple[dict, str]:
    """({login: {"pl", "deposit", "withdraw", "close"}}, error sentence) for the dates. deposit is the money deposited on the account in those days (balance entries
    of the deposit kind, withdrawals are not taken off); withdraw is the money taken out of the account in those days (balance entries of the withdrawal kind, as a positive amount). Values are MT5 cents, rounded to the cent only to remove floating point noise. pl is the account's closed P/L, the same the All MT5 accounts page shows as the client
    result (trade profit, swap, commission and fees of the deals closed in those days). close is its balance at the end of the last day, worked out
    as that page does (the balance now less everything MT5 booked after that day); None for an account opened after the last day."""
    from mt5.period import balance_statement, blank, read_period
    from .views_staff import _mt5_users_rows
    data = _mt5_users_rows()
    found, after_end, after_open, error = read_period(start, end, until=data.get("server_now"))
    if error:
        return {}, str(error)
    day_start = datetime.combine(start, time.min, tzinfo=dt_timezone.utc)
    day_end = datetime.combine(end, time.max, tzinfo=dt_timezone.utc)
    zero = {"balance": 0.0, "credit": 0.0}
    out = {}
    for r in data["rows"]:
        f = found.get(r["login"], blank())
        got = balance_statement(r["balance"], r["registration"], after_end.get(r["login"], zero)["balance"], after_open.get(r["login"], zero)["balance"], f, day_start, day_end)
        out[r["login"]] = {"pl": round(f["pl"], 2), "deposit": round(f["deposits"], 2), "withdraw": round(f["withdrawals"], 2), "trades": int(f["trades"]), "close": None if got is None else got[1]}
    return out, ""


def with_period(accounts: list[dict], start: date, end: date, problem: str = "") -> dict:
    """Adds "pl" (closed P/L for the dates) and "close" (balance at the end of them) to each account, and says which dates: {"pl_from", "pl_to",
    "pl_error"}. Both are None when they cannot be read."""
    figures, error = ({}, problem) if problem else period_figures(start, end)
    for a in accounts:
        mine = None if error else figures.get(a["login"], {"pl": 0.0, "close": None})
        a["pl"], a["close"] = (None, None) if mine is None else (mine["pl"], mine["close"])
    return {"pl_from": start.isoformat(), "pl_to": end.isoformat(), "pl_error": error}


def group_sharing(group: str) -> dict:
    """The split typed for this group on the All MT5 accounts page, for the read-only sheet: {"our_pct": "50.00" (what we share = 100 - client / partner %,
    that is A-book + B-book) or None, "split": {"c", "a", "b"} or None}. Read only."""
    from .models import BookGroupSplit
    row = BookGroupSplit.objects.filter(group_name__iexact=group).first() if group else None
    if row is None:
        return {"our_pct": None, "split": None}
    return {"our_pct": f"{Decimal(100) - row.c_pct:.2f}", "split": {"c": f"{row.c_pct:.2f}", "a": f"{row.a_pct:.2f}", "b": f"{row.b_pct:.2f}"}}


def group_accounts(group: str, limit: int | None = MOST_LISTED) -> dict:
    """{"accounts": [...], "error": sentence} for the list under the group picker: every account of the group, with what the desk needs to choose one.
    Reads only. Names are the ones MT5 holds for the account, as on the page's single-account view."""
    from mt5.models import GroupMapping
    from .views_staff import _mt5_users_rows
    if not GroupMapping.objects.filter(group__name=group, kind="live").exists():
        return {"accounts": [], "error": "Choose one of the groups in the list."}
    rows = [r for r in _mt5_users_rows()["rows"] if r["group"].lower() == group.lower()]      # the same group, whatever the letter case MT5 holds it in
    out = [{"login": r["login"], "name": r["name"] or "", "group": group, "currency": r["currency"], "demo": r["kind"] == "demo",
            "balance": round(r["balance"] or 0, 2), "equity": round(r["equity"] or 0, 2)} for r in rows]
    out.sort(key=lambda a: a["login"])
    return {"accounts": out if limit is None else out[:limit], "total": len(out), "error": ""}


def parse_dates(start_text: str, end_text: str, today: date) -> tuple[date, date, str]:
    """(from, to, problem). Empty dates mean this month so far; a problem is a sentence for the screen."""
    def day(text, default):
        try:
            return date.fromisoformat((text or "").strip())
        except ValueError:
            return default
    start, end = day(start_text, today.replace(day=1)), day(end_text, today)
    if start > end:
        return start, end, "The first day is after the last day."
    if (end - start).days >= MOST_DAYS:
        return start, end, "Choose dates that are less than a year apart."
    return start, end, ""


def _rows_with_period(group: str, start: date, end: date):
    """The group's USD live accounts with their figures for the dates and their balance at both ends, the way the All MT5 accounts page builds them."""
    from mt5.period import balance_statement, blank, read_period
    from .views_staff import _mt5_users_rows
    data = _mt5_users_rows()
    rows = [r for r in data["rows"] if r["group"] == group]
    found, after_end, after_open, error = read_period(start, end, until=data.get("server_now"))
    if error:
        return rows, [], error
    day_start = datetime.combine(start, time.min, tzinfo=dt_timezone.utc)
    day_end = datetime.combine(end, time.max, tzinfo=dt_timezone.utc)
    zero = {"balance": 0.0, "credit": 0.0}
    closed = []
    for r in rows:
        if r["currency"] != "USD" or r["kind"] == "demo":
            continue
        r["period"] = found.get(r["login"], blank())
        ch, op = after_end.get(r["login"], zero), after_open.get(r["login"], zero)
        got = balance_statement(r["balance"], r["registration"], ch["balance"], op["balance"], r["period"], day_start, day_end)
        if got is None:
            r["close"] = None
            continue
        opening, close, other = got
        r["close"] = {"balance": close, "credit": round((r["credit"] or 0) - ch["credit"], 2), "open": opening, "other": other}
        closed.append(r)
    return rows, closed, ""


def _withdrawals(logins: list[int], start: date, end: date) -> dict:
    ops = ServerOperation.objects.filter(action="settle_dr", ok=True, login__in=logins).select_related("actor")
    last = list(ops.order_by("-at")[:LAST_SHOWN])
    in_dates = ops.filter(at__date__gte=start, at__date__lte=end).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    return {"last": last, "newest": last[0] if last else None, "in_dates": in_dates}


def group_box(group: str, start: date, end: date) -> dict:
    """Everything the box shows for one group. {"error": sentence} when something cannot be read."""
    from mt5.models import GroupMapping
    mapping = GroupMapping.objects.filter(group__name=group, kind="live").select_related("group").first()
    if mapping is None:
        return {"error": "Choose one of the groups in the list."}
    rows, closed, error = _rows_with_period(group, start, end)
    if error:
        return {"error": f"MT5 could not be read for those dates: {error}"}
    logins = [r["login"] for r in rows]
    box = {"group": group, "start": start, "end": end, "book": mapping.book, "accounts": len(rows), "counted": len(closed), "error": "",
           "withdrawals": _withdrawals(logins, start, end), "split": None, "a_side": None, "note": ""}
    name_of = lambda r: ""                                                                                   # noqa: E731  (logins only, no names)
    b_table = mt5_books.book_table(closed, "b", name_of)
    a_table = mt5_books.book_table(closed, "a", name_of)
    if a_table["rows"]:
        box["a_side"] = {"accounts": a_table["accounts"], "result": a_table["total"]["result"]}
    if b_table["rows"]:
        splits = mt5_books.read_splits([x["login"] for x in b_table["rows"]])
        table = mt5_books.split_table(b_table, splits, None, mt5_books.read_group_splits())
        box["split"] = next((x for x in table["rows"] if x["group"] == group), None)
        box["parts_ok"] = table["parts_ok"]
    elif mapping.book == "A":
        box["note"] = "This is an A-book group: nothing stays as B-book, the clients' whole result is passed to the liquidity provider."
    else:
        box["note"] = "No B-book trading in these dates for this group."
    last = box["withdrawals"]["newest"]
    split = box["split"]
    # the A-book % typed on the last withdrawal against the group's own A-book %: a difference is shown, not hidden
    box["a_pct_differs"] = bool(last and last.a_pct is not None and split and split["a"] is not None and Decimal(str(split["a"])) != last.a_pct)
    return box
