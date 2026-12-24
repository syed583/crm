"""The A-book sheet kept day by day: one record per server day (the LP side, the client side, net profit), the history list, and the check of a kept day against a
fresh reading of MT5.

A record is made once the day is over and all figures of the sheet are known (every LP line and the client side). It is never replaced unless it is made again on
purpose (abook_record --force) or the team saves new investment/credit figures for that day. Manual figures (pending withdrawal, investment, LUNARO credit) are the
team's: pending is not in the record (company P/L = net profit - pending is worked out when the day is shown), investment and credit are, as used that day.
Read only toward MT5 and PrimeXM; the only thing written is the record file under coverage_eod/abook_days.
"""
from __future__ import annotations

import os
import time as time_module
from datetime import date, datetime, timedelta, timezone

from mt5 import abook_sheet, coverage_eod
from mt5.coverage_eod import _read_json, _write, store

RED_OVER = 1.00                 # a gap above this many USD is shown in red
WAIT_AFTER_MIDNIGHT = timedelta(minutes=20)      # every LP's server day is over by then (the latest is UTC+0)


def _file(day: date):
    return store() / "abook_days" / f"{day.isoformat()}.json"


def record_for(day: date) -> dict | None:
    return _read_json(_file(day))


def sheet_for(day: date, environ=None, fresh_clients: bool = False, ask_collector: bool = False) -> dict:
    """The whole sheet of one day, worked out now: {"lp", "clients", "net"}. fresh_clients: read MT5's daily reports again instead of the kept day."""
    from mt5 import primexm_page
    rows = coverage_eod.period_figures(day, day, environ=environ, ask_collector=ask_collector)["rows"]
    lp = abook_sheet.lp_side(day, rows, primexm_page.lp_row(day, day), environ)
    try:
        reading = abook_sheet.client_for(day, environ, fresh=fresh_clients)
    except Exception:
        reading = None
    clients = abook_sheet.client_side(reading)
    return {"lp": lp, "clients": clients, "net": abook_sheet.net_profit(lp, clients)}


def closed(day: date, now: datetime | None = None) -> bool:
    now = now or coverage_eod.utc_now()
    return now >= datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc) + WAIT_AFTER_MIDNIGHT


def make_record(day: date, sheet: dict, now: datetime | None = None) -> dict:
    lp, clients = sheet["lp"], sheet["clients"]
    return {
        "day": day.isoformat(),
        "saved_at": (now or coverage_eod.utc_now()).timestamp(),
        "lp": [{k: l[k] for k in ("label", "credit", "equity", "investment", "total")} for l in lp["lines"]],
        "lp_total": dict(lp["total"]),
        "clients": [{k: l[k] for k in ("label", "credit", "equity", "balance")} for l in clients["lines"]],
        "client_total": {k: clients["total"][k] for k in ("credit", "equity", "balance")},
        "net": sheet["net"],
        "investment_from": lp["saved_on"].isoformat() if lp.get("saved_on") else None,
    }


def save_day(day: date, environ=None, now: datetime | None = None, force: bool = False, sheet: dict | None = None) -> str:
    """Keep the record of a finished day. Says what happened in words; never replaces a kept day unless force; never keeps a day that is not over or not complete."""
    now = now or coverage_eod.utc_now()
    if _file(day).exists() and not force:
        return f"{day}: kept already"
    if not closed(day, now):
        return f"{day}: the day is not over yet on every LP's clock"
    sheet = sheet or sheet_for(day, environ)
    if sheet["net"] is None:
        why = abook_sheet.net_reason(sheet["lp"], sheet["clients"]) or "a figure is missing"
        return f"{day}: not kept, the net profit is not known ({why})"
    _write(_file(day), make_record(day, sheet, now))
    return f"{day}: kept (net profit {sheet['net']:,.2f})"


def refresh_if_kept(day: date, environ=None) -> None:
    """After the team saves new investment/credit figures for a day that has a record: make the record again on purpose. Never raises."""
    try:
        if _file(day).exists():
            save_day(day, environ, force=True)
    except Exception:
        pass


def auto_records(environ=None, now: datetime | None = None) -> str:
    """For the collector: keep the record of each of the last three finished days that has none yet. Off unless ABOOK_AUTO_RECORD=1 in .env. Never raises."""
    env = os.environ if environ is None else environ
    if env.get("ABOOK_AUTO_RECORD") != "1":
        return "off"
    now = now or coverage_eod.utc_now()
    out = []
    for back in (1, 2, 3):
        day = (now + timedelta(hours=abook_sheet.client_offset(environ))).date() - timedelta(days=back)
        try:
            out.append(save_day(day, environ, now))
        except Exception as exc:
            out.append(f"{day}: not kept ({type(exc).__name__})")
    return "; ".join(out)


def _gap(saved, now_value) -> dict:
    if saved is None or now_value is None:
        return {"saved": saved, "now": now_value, "diff": None, "red": saved != now_value}
    diff = round(now_value - saved, 2)
    return {"saved": saved, "now": now_value, "diff": diff, "red": abs(diff) > RED_OVER}


def check_record(rec: dict, fresh: dict) -> list[dict]:
    """The kept record against a fresh reading of MT5 (fresh = sheet_for(day, fresh_clients=True)): per LP and for the totals, each figure with both numbers
    and the gap; red when the gap is over 1.00 USD (or a figure is there on one side only)."""
    out = []
    now_lp = {l["label"]: l for l in fresh["lp"]["lines"]}
    for l in rec["lp"]:
        n = now_lp.get(l["label"], {})
        for field in ("credit", "equity", "investment", "total"):
            out.append({"side": "LP side", "label": l["label"], "field": field, **_gap(l[field], n.get(field))})
    for field in ("credit", "equity", "investment", "total"):
        out.append({"side": "LP side", "label": "Total", "field": field, **_gap(rec["lp_total"].get(field), fresh["lp"]["total"].get(field))})
    if fresh["clients"]:
        now_cl = {l["label"]: l for l in fresh["clients"]["lines"]}
        for l in rec["clients"]:
            n = now_cl.get(l["label"], {})
            for field in ("credit", "equity", "balance"):
                out.append({"side": "Client side", "label": l["label"], "field": field, **_gap(l[field], n.get(field))})
        for field in ("credit", "equity", "balance"):
            out.append({"side": "Client side", "label": "Total", "field": field, **_gap(rec["client_total"][field], fresh["clients"]["total"][field])})
    else:
        out.append({"side": "Client side", "label": "Total", "field": "balance", **_gap(rec["client_total"]["balance"], None)})
    out.append({"side": "Net profit", "label": "Net profit", "field": "net", **_gap(rec["net"], fresh["net"])})
    return out


def history(days: int, today: date) -> dict:
    """The last `days` server days before `today`, newest first: each with its record (or None), the pending withdrawal and the company P/L."""
    rows = []
    for back in range(1, days + 1):
        day = today - timedelta(days=back)
        rec = record_for(day)
        pend = abook_sheet.pending_info(day)
        company = abook_sheet.company_pl(rec["net"], pend["amount"]) if rec else None
        rows.append({"day": day, "rec": rec, "saved_at": datetime.fromtimestamp(rec["saved_at"], tz=timezone.utc) if rec else None, "pending": pend, "company": company})
    return {"rows": rows, "kept": sum(1 for r in rows if r["rec"])}
