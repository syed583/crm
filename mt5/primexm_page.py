"""What the LP page shows of the PrimeXM B2B account. Only the database is read here (the rows, the days and the fetch log written by mt5/primexm_sync.py): this module never
calls PrimeXM, never starts the reader and never reads a PXM_ setting."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.db import connection

from mt5 import primexm_statement as ps
from mt5.models import PrimexmDay, PrimexmFetch, PrimexmRow

STALE_AFTER_DAYS = 3
DETAIL_DAYS = 31


def _stale(account: str) -> bool:
    days = set()
    for f in PrimexmFetch.objects.filter(account=account).order_by("-started_at", "-id")[:40]:
        if f.ok:
            break
        days.add(f.started_at.date())
    return len(days) >= STALE_AFTER_DAYS


def context() -> dict | None:
    """The PrimeXM panel of the LP page, or None when the job has never run. Before `manage.py migrate` has made the tables the page says so instead of failing."""
    if "mt5_primexmfetch" not in connection.introspection.table_names():
        return {"missing_tables": True}
    last = PrimexmFetch.objects.order_by("-started_at", "-id").first()
    if last is None:
        return None
    account = last.account
    last_ok = PrimexmFetch.objects.filter(account=account, ok=True).order_by("-started_at", "-id").first()
    stale = _stale(account)
    if stale:
        status, status_word = "stale", "STALE"
    elif not last.ok:
        status, status_word = "failed", "FAILED"
    elif last.reconciles is False:
        status, status_word = "mismatch", "DOES NOT RECONCILE"
    elif last_ok is None:
        status, status_word = "none", "NO DATA"
    else:
        status, status_word = "ok", "OK"
    summary = last_ok.summary if last_ok else {}
    days = list(PrimexmDay.objects.filter(account=account).order_by("-day"))
    detail = {}
    if days:
        funded = summary.get("funded_through")
        from datetime import date
        funded_day = date.fromisoformat(funded) if funded else days[-1].day
        since = days[0].day - timedelta(days=DETAIL_DAYS)
        for r in PrimexmRow.objects.filter(account=account, time__date__gte=since).order_by("time", "seq"):
            row = {"time": r.time, "wallet": r.wallet, "amount": r.amount, "comment": r.comment, "ticket": r.ticket, "symbol": ps._symbol(r.comment),
                   "kind": ps.KIND_LABEL[ps.classify({"type": r.type, "wallet": r.wallet, "comment": r.comment, "time": r.time}, funded_day)]}
            detail.setdefault(r.time.date(), []).append(row)
    for d in days:
        d.pnl_total = d.pnl + d.unread                      # the profit/loss of the day, with any part PrimeXM gave only as a total
        d.detail = detail.get(d.day, [])
        d.detail_kept = d.day >= (days[0].day - timedelta(days=DETAIL_DAYS))
    totals = {k: Decimal(v) for k, v in (summary.get("totals") or {}).items()}
    return {"account": account, "status": status, "status_word": status_word, "last": last, "last_ok": last_ok, "stale": stale, "days": days, "summary": summary, "totals": totals,
            "error": "" if last.ok else last.error, "flags": summary.get("flags", []), "bad_days": summary.get("bad_days", []), "detail_days": DETAIL_DAYS,
            "newest_day": days[0].day if days else None}
