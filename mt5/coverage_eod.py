"""End of day (EOD) of the LP coverage accounts, for one chosen day. Read only.

One row per coverage account (mt5.coverage.read does the MT5 side: no new connection code): balance at the start and at the end of the day, the day's
closed trades, swap, commission, fees, deposits, withdrawals and the net result. Equity, floating P/L and the open positions at the END of a past day
cannot be asked from MT5 afterwards, so the job loop saves a reading of every account regularly (see take_snapshots) and a past day shows the last
reading taken before its server midnight. Without one they are "not available", never made up. Today's row shows the account as it is now.

Files (no database, nothing to migrate) are in BASE_DIR/coverage_eod/: rows/<day>/<login>.json for a finished day that was read, snap/<login>/<utc time>.json
for the readings. They hold figures only: no password, token or name of a person.
"""

from __future__ import annotations

import json
import time as time_module
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings

from . import coverage

ROW_FRESH_SECONDS = 120            # a row of today (or of a day that may not be over yet) is read again after this long
SNAP_EVERY_SECONDS = 600           # take_snapshots() does nothing if the last round was this recent
KEEP_DAYS = 90
MONEY = ("opening_balance", "closing_balance", "net_result")


def store() -> Path:
    return Path(getattr(settings, "COVERAGE_EOD_DIR", None) or Path(settings.BASE_DIR) / "coverage_eod")


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def day_end_utc(day: date, offset_hours: int | None) -> datetime:
    """The moment the server day `day` ends (the next server midnight), in UTC. An unknown offset is taken as 0 and says so on the page."""
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1) - timedelta(hours=offset_hours or 0)


def snapshot_for(login: int, day: date, offset_hours: int | None) -> dict | None:
    """The last saved reading of the account taken before the server day ended (and not older than a day before it ended)."""
    folder = store() / "snap" / str(login)
    if not folder.is_dir():
        return None
    end = day_end_utc(day, offset_hours)
    best = None
    for f in folder.glob("*.json"):
        data = _read_json(f)
        if not data or "taken_at" not in data:
            continue
        taken = datetime.fromtimestamp(data["taken_at"], tz=timezone.utc)
        if end - timedelta(hours=24) <= taken <= end and (best is None or taken > best[0]):
            best = (taken, data)
    return best[1] if best else None


def take_snapshots(api=None, environ=None, force: bool = False) -> str:
    """Read every coverage account now and keep the reading (balance, equity, floating P/L, open positions). Read only. Skipped when the last round
    was less than SNAP_EVERY_SECONDS ago. For the job loop."""
    accounts, problems = coverage.configured(environ)
    if not accounts:
        return "no coverage accounts in .env"
    marker = store() / "snap" / "last_round.json"
    last = _read_json(marker)
    if not force and last and time_module.time() - last.get("at", 0) < SNAP_EVERY_SECONDS:
        return "read a few minutes ago"
    today = utc_now().date()
    saved, failed = 0, 0
    for acct in accounts:
        r = coverage.read(acct, today, today, api=api, path=coverage.terminal_path(environ))
        if not r["ok"]:
            failed += 1
            continue
        _write(store() / "snap" / str(acct["login"]) / f"{utc_now():%Y%m%dT%H%M%S}.json",
               {"taken_at": r["read_at"], "balance": r["balance"], "equity": r["equity"], "floating": r["floating"], "credit": r["credit"], "currency": r["currency"],
                "positions": r["positions"], "server_utc_offset": r["server_utc_offset"]})
        saved += 1
        _prune(acct["login"])
    _write(marker, {"at": time_module.time()})
    return f"{saved} account(s) saved" + (f", {failed} not read" if failed else "")


def _prune(login: int) -> None:
    folder = store() / "snap" / str(login)
    limit = time_module.time() - KEEP_DAYS * 86400
    for f in folder.glob("*.json"):
        try:
            if f.stat().st_mtime < limit:
                f.unlink()
        except OSError:
            pass


def _row(r: dict, day: date, today_server: date | None) -> dict:
    """The page's row from coverage.read(), with the end-of-day equity, floating P/L and open positions from the reading kept for that day."""
    offset = r["server_utc_offset"]
    row = {"n": r["n"], "name": r["name"], "login": r["login"], "server": r["server"], "ok": True, "error": "", "currency": r["currency"],
           "opening_balance": r["opening_balance"], "closing_balance": r["closing_balance"],
           "closed_trades": r["trade"]["deals"], "closed_lots": r["trade"]["lots"], "gross_profit": r["trade"]["profit"], "swap": r["trade"]["swap"],
           "commission": r["trade"]["commission"], "fees": r["trade"]["fee"], "deposits": r["money"]["deposits"], "withdrawals": r["money"]["withdrawals"],
           "other": r["money"]["other"], "net_result": r["net_result"], "server_utc_offset": offset, "offset_from": r["server_utc_offset_from"],
           "read_at": r["read_at"]}
    if today_server is not None and day >= today_server:
        row.update(eod="live", equity=r["equity"], floating=r["floating"], positions_count=r["positions"]["count"], positions_lots=r["positions"]["lots"], eod_at=r["read_at"])
    else:
        snap = snapshot_for(r["login"], day, offset)
        if snap:
            row.update(eod="saved", equity=snap["equity"], floating=snap["floating"], positions_count=snap["positions"]["count"], positions_lots=snap["positions"]["lots"], eod_at=snap["taken_at"])
        else:
            row.update(eod="none", equity=None, floating=None, positions_count=None, positions_lots=None, eod_at=None)
    row["flags"] = flags(row)
    return row


def flags(row: dict) -> list[str]:
    out = []
    if row.get("equity") is not None and row["equity"] < 0:
        out.append("negative equity")
    if row.get("positions_count"):
        out.append(f"{row['positions_count']} open position{'s' if row['positions_count'] != 1 else ''} at the end of the day")
    return out


def day_figures(day: date, api=None, environ=None, refresh: bool = False, now: datetime | None = None) -> dict:
    """{"day", "rows", "totals", "problems", "window", "offsets"} for one server day. A row of a finished day that was read is kept and reused."""
    accounts, problems = coverage.configured(environ)
    now = now or utc_now()
    rows = []
    for acct in accounts:
        cache_file = store() / "rows" / day.isoformat() / f"{acct['login']}.json"
        cached = _read_json(cache_file)
        finished = day <= now.date() - timedelta(days=2)
        if cached and not refresh and (finished or time_module.time() - cached.get("read_at", 0) < ROW_FRESH_SECONDS) and cached.get("version") == 1:
            rows.append(cached)
            continue
        r = coverage.read(acct, day, day, api=api, path=coverage.terminal_path(environ))
        if not r["ok"]:
            if cached and cached.get("version") == 1:            # MT5 cannot be started from here (the web service): show what the collector saved, and say so
                rows.append({**cached, "stale": True, "stale_error": r["error"], "stale_at": datetime.fromtimestamp(cached.get("read_at", 0), tz=timezone.utc)})
            else:
                rows.append({"n": acct["n"], "name": acct["name"], "login": acct["login"], "server": acct["server"], "ok": False, "error": r["error"], "flags": []})
            continue
        offset = r["server_utc_offset"]
        today_server = (now + timedelta(hours=offset or 0)).date()
        row = _row(r, day, today_server)
        row["version"] = 1
        _write(cache_file, row)                                      # kept for a day that is over and, for today, as the last reading
        rows.append(row)
    rows.sort(key=lambda x: (x["name"].lower(), x["login"]))
    return {"day": day, "rows": rows, "totals": totals(rows), "problems": problems, "window": window_text(day, rows)}


def collect(api=None, environ=None, now: datetime | None = None) -> str:
    """Read MT5 now and keep the rows of today and yesterday (server days) and a reading of every account. For a scheduled task that runs where MT5 can start;
    the web page then shows what was kept. Read only."""
    now = now or utc_now()
    out = []
    for back in (0, 1):
        res = day_figures((now + timedelta(hours=3)).date() - timedelta(days=back), api=api, environ=environ, refresh=True, now=now)
        out.append(f"{res['day']}: {sum(1 for r in res['rows'] if r['ok'] and not r.get('stale'))} read, {sum(1 for r in res['rows'] if not r['ok'] or r.get('stale'))} not read")
    out.append("readings: " + take_snapshots(api=api, environ=environ, force=True))
    return "; ".join(out)


def totals(rows: list[dict]) -> dict:
    """Sums over the accounts that were read, in USD only (an account in another currency is listed but not added)."""
    ok = [r for r in rows if r["ok"] and r["currency"] == "USD"]
    t = {"accounts": len(ok), "other_currency": sum(1 for r in rows if r["ok"] and r["currency"] != "USD"), "not_read": sum(1 for r in rows if not r["ok"])}
    for k in ("opening_balance", "closing_balance", "closed_trades", "closed_lots", "gross_profit", "swap", "commission", "fees", "deposits", "withdrawals", "other", "net_result"):
        t[k] = round(sum(r[k] for r in ok), 2)
    for k in ("equity", "floating", "positions_count", "positions_lots"):
        known = [r[k] for r in ok if r[k] is not None]
        t[k] = round(sum(known), 2) if known else None
        t[k + "_missing"] = len(ok) - len(known)
    t["flagged"] = sum(1 for r in rows if r.get("flags"))
    return t


def window_text(day: date, rows: list[dict]) -> str:
    offsets = {(r["server_utc_offset"], r["offset_from"]) for r in rows if r["ok"]}
    if not offsets:
        return f"MT5 server day {day:%d %b %Y}, 00:00:00 to 23:59:59 on each coverage server's own clock."
    parts = sorted({("UTC%+d (%s)" % (o, src)) if o is not None else "UTC offset unknown, UTC assumed for picking the end-of-day reading" for o, src in offsets})
    return f"MT5 server day {day:%d %b %Y}, 00:00:00 to 23:59:59 on each coverage server's own clock. Server clock: {'; '.join(parts)}."
