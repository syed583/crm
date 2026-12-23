"""What the LP page shows of the PrimeXM B2B account. Only the database is read here (the rows, the days and the fetch log written by mt5/primexm_sync.py): this module never
calls PrimeXM, never starts the reader and never reads a PXM_ setting."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.db import connection

from mt5 import primexm_statement as ps
from mt5.models import PrimexmDay, PrimexmExportRow, PrimexmFetch, PrimexmImport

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
    summary = last.summary if (last.summary or {}).get("flags") is not None and "flags" in (last.summary or {}) else ((last_ok.summary if last_ok else {}) or {})
    days_all = list(PrimexmDay.objects.filter(account=account).order_by("-day"))
    missing = [d for d in days_all if d.status == "missing"]
    mismatched = [d for d in days_all if d.status == "mismatch"]
    if stale:
        status, status_word = "stale", "STALE"
    elif not last.ok:
        status, status_word = "failed", "FAILED"
    elif mismatched or last.reconciles is False:
        status, status_word = "mismatch", "DOES NOT RECONCILE"
    elif missing:
        status, status_word = "missing", "EXPORT MISSING"
    elif last_ok is None:
        status, status_word = "none", "NO DATA"
    else:
        status, status_word = "ok", "OK"
    days = days_all
    detail = {}
    if days:
        funded = summary.get("funded_through")
        from datetime import date
        funded_day = date.fromisoformat(funded) if funded else days[-1].day
        since = days[0].day - timedelta(days=DETAIL_DAYS)
        for r in PrimexmExportRow.objects.filter(account=account, time__date__gte=since).order_by("time", "seq"):
            row = {"time": r.time, "wallet": r.wallet, "amount": r.amount, "comment": r.comment, "ticket": r.ticket, "symbol": ps._symbol(r.comment),
                   "kind": ps.KIND_LABEL[ps.classify({"type": r.type, "wallet": r.wallet, "comment": r.comment, "time": r.time}, funded_day)]}
            detail.setdefault(r.time.date(), []).append(row)
    for d in days:
        d.pnl_total = d.pnl + d.unread                      # the profit/loss of the day, with any part given only as a total
        d.detail = detail.get(d.day, [])
        d.detail_kept = d.day >= (days[0].day - timedelta(days=DETAIL_DAYS))
    totals = {k: Decimal(v) for k, v in (summary.get("totals") or {}).items()}
    return {"account": account, "status": status, "status_word": status_word, "last": last, "last_ok": last_ok, "stale": stale, "days": days, "summary": summary, "totals": totals,
            "error": "" if last.ok else last.error, "flags": summary.get("flags", []), "bad_days": summary.get("bad_days", []), "missing_days": summary.get("missing_days", []), "api_days": summary.get("api_days", []), "inbox": ((last.summary or {}).get("inbox") or {}), "detail_days": DETAIL_DAYS,
            "newest_day": days[0].day if days else None, "last_import": PrimexmImport.objects.filter(account=account).order_by("-imported_at", "-id").first()}


def lp_row(start, end):
    """The PrimeXM B2B account as one line of the "What we pay the liquidity provider" table (same columns as a coverage account), from the stored days only (no call to PrimeXM).
    None when PrimeXM is not set up or has no day in these dates. A day without its export makes the line "not read", never zeros."""
    if "mt5_primexmfetch" not in connection.introspection.table_names():
        return None
    last = PrimexmFetch.objects.order_by("-started_at", "-id").first()
    if last is None:
        return None
    account = last.account
    days = list(PrimexmDay.objects.filter(account=account, day__gte=start, day__lte=end).order_by("day"))
    if not days:
        return None
    row = {"name": "PrimeXM B2B", "login": account, "currency": "USD", "stale": False, "excluded": 0, "equity": None, "floating": None, "positions_count": None, "positions_lots": None,
           "closed_trades": 0, "closed_lots": 0, "fees": 0.0}
    missing = [d.day.isoformat() for d in days if d.status == "missing"]
    if missing:
        return {**row, "ok": False, "error": "EXPORT MISSING for " + ", ".join(missing) + ": drop the PrimeXM wallet export in the inbox"}
    f = lambda v: float(round(v, 2))
    pnl = sum(d.pnl + d.unread for d in days)
    swap, comm = sum(d.swap for d in days), sum(d.commission for d in days)
    notes = [f"from the PrimeXM wallet export, to {days[-1].day.day} {days[-1].day:%b}"]
    api = [d.day.day for d in days if d.status == "api_only"]
    if api:
        notes.append("days " + ", ".join(str(x) for x in api) + f" {days[-1].day:%b} from PrimeXM API rows (no export)")
    bad = [d.day for d in days if d.status in ("mismatch", "after_missing")]
    if bad:
        notes.append(f"DOES NOT RECONCILE with PrimeXM's balance on {len(bad)} day(s)")
    return {**row, "ok": True, "note": "; ".join(notes), "opening_balance": f(days[0].opening), "closing_balance": f(days[-1].closing),
            "deposits": f(sum(d.deposits for d in days)), "withdrawals": f(-sum(d.withdrawals for d in days)), "gross_profit": f(pnl), "swap": f(swap), "commission": f(comm),
            "net_result": f(pnl + swap + comm), "other": f(sum(d.compensation + d.other for d in days))}
