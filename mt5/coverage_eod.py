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


EOD_RULE = 2                    # 2: the first reading just after the server midnight is the day-end figure (the team's sheet does the same); kept rows of rule 1 are read again
AFTER_END_WINDOW = timedelta(minutes=15)


def snapshot_for(login: int, day: date, offset_hours: int | None) -> dict | None:
    """The day-end reading of the account: the first saved reading taken in the 15 minutes after the server day ended (the market is closed then, so it is the
    closing figure and it is what the team's A-book sheet takes). When there is none, the last reading before the end (not older than a day before it)."""
    folder = store() / "snap" / str(login)
    if not folder.is_dir():
        return None
    end = day_end_utc(day, offset_hours)
    before = after = None
    for f in folder.glob("*.json"):
        data = _read_json(f)
        if not data or "taken_at" not in data:
            continue
        taken = datetime.fromtimestamp(data["taken_at"], tz=timezone.utc)
        if end - timedelta(hours=24) <= taken <= end and (before is None or taken > before[0]):
            before = (taken, data)
        elif end < taken <= end + AFTER_END_WINDOW and (after is None or taken < after[0]):
            after = (taken, data)
    best = after or before
    return best[1] if best else None


def readings_near(login: int, at: datetime) -> dict:
    """Read only. The saved readings of one account on each side of the moment `at` (a UTC datetime): {"before": reading or None, "after": reading or None}.
    A reading is {"at": UTC datetime, "balance", "equity", "credit", "floating", "currency"}. Nothing is guessed or mixed: they are the files as saved."""
    folder = store() / "snap" / str(login)
    out = {"before": None, "after": None}
    if not folder.is_dir():
        return out
    for f in folder.glob("*.json"):
        data = _read_json(f)
        if not data or "taken_at" not in data:
            continue
        taken = datetime.fromtimestamp(data["taken_at"], tz=timezone.utc)
        item = {"at": taken, **{k: data.get(k) for k in ("balance", "equity", "credit", "floating", "currency")}}
        if taken <= at and (out["before"] is None or taken > out["before"]["at"]):
            out["before"] = item
        if taken >= at and (out["after"] is None or taken < out["after"]["at"]):
            out["after"] = item
    return out


def readings_between(login: int, start: datetime, end: datetime) -> list[dict]:
    """Read only. Every saved reading of one account from `start` to `end` (UTC datetimes), oldest first: {"at", "balance", "equity", "credit", "floating"}."""
    folder = store() / "snap" / str(login)
    found = []
    if folder.is_dir():
        for f in folder.glob("*.json"):
            data = _read_json(f)
            if not data or "taken_at" not in data:
                continue
            taken = datetime.fromtimestamp(data["taken_at"], tz=timezone.utc)
            if start <= taken <= end:
                found.append({"at": taken, **{k: data.get(k) for k in ("balance", "equity", "credit", "floating")}})
    return sorted(found, key=lambda x: x["at"])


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


STALE_AFTER = timedelta(minutes=30)      # a reading older than this is shown as late (the collector saves one about every 10 minutes)


def last_reading_at(login: int) -> datetime | None:
    """When the newest saved reading of an account was taken (from the file names, which are UTC stamps: no file is opened)."""
    folder = store() / "snap" / str(login)
    if not folder.is_dir():
        return None
    names = sorted(f.stem for f in folder.glob("2*.json"))
    for name in reversed(names):
        try:
            return datetime.strptime(name, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def reading_status(environ=None, now: datetime | None = None) -> dict:
    """For the LP page: when the collector last finished a round and when each coverage account was last read, late ones marked. Read only."""
    now = now or utc_now()
    accounts, _problems = coverage.configured(environ)
    age = collector_age()
    round_at = None if age is None else now - timedelta(seconds=age)
    lines = []
    for acct in accounts:
        at = last_reading_at(acct["login"])
        lines.append({"name": acct.get("name") or str(acct["login"]), "login": acct["login"], "at": at, "late": at is None or now - at > STALE_AFTER,
                      "minutes": None if at is None else int((now - at).total_seconds() // 60)})
    return {"round_at": round_at, "round_minutes": None if age is None else int(age // 60), "lines": lines, "late": sum(1 for l in lines if l["late"]),
            "round_late": age is None or age > STALE_AFTER.total_seconds()}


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
           "read_at": r["read_at"], "excluded": r.get("excluded", 0.0), "opening_set": r.get("opening_set")}
    shift = row["excluded"] or 0.0                                  # money set aside in .env (COVERAGE_n_OPENING) is out of the equity too
    if today_server is not None and day >= today_server:
        row.update(eod="live", equity=round(r["equity"] - shift, 2), credit=r.get("credit"), floating=r["floating"], positions_count=r["positions"]["count"], positions_lots=r["positions"]["lots"], eod_at=r["read_at"])
    else:
        snap = snapshot_for(r["login"], day, offset)
        if snap:
            row.update(eod="saved", equity=round(snap["equity"] - shift, 2), credit=snap.get("credit"), floating=snap["floating"], positions_count=snap["positions"]["count"], positions_lots=snap["positions"]["lots"], eod_at=snap["taken_at"])
        else:
            row.update(eod="none", equity=None, credit=None, floating=None, positions_count=None, positions_lots=None, eod_at=None)
    row["flags"] = flags(row)
    return row


def flags(row: dict) -> list[str]:
    out = []
    if row.get("equity") is not None and row["equity"] < 0:
        out.append("negative equity")
    if row.get("positions_count"):
        out.append(f"{row['positions_count']} open position{'s' if row['positions_count'] != 1 else ''} at the end of the day")
    return out


MAX_DAYS = 400
SHIFT_TOLERANCE = 1.00          # an opening shift that moves by more than this between two reads is not believed (see _steady)


def pin_shift(login: int, amount: float, environ=None) -> str:
    """Set the remembered opening shift of one account by hand (what the page showed while MT5's deal history was complete, e.g. -70.00 for the money
    "before the opening, not counted"). Only the account's number and the amount are kept: no password. Returns a sentence for the person who ran it."""
    accounts, _problems = coverage.configured(environ)
    acct = next((a for a in accounts if a["login"] == login), None)
    if not acct:
        return f"No coverage account with login {login} in .env."
    if not acct.get("opening"):
        return f"{acct['name']} ({login}) has no COVERAGE_n_OPENING in .env, so there is no opening shift to set."
    _write(store() / "opening_shift" / f"{login}.json", {"override": _override(acct), "excluded": float(amount), "at": time_module.time(), "pinned": True})
    return f"{acct['name']} ({login}): the opening shift is now {float(amount):,.2f}. Past days that read differently by more than {SHIFT_TOLERANCE:.2f} will use it and say so."


def _steady(acct: dict, row: dict) -> dict:
    """_steady_shift, then the figures as MT5 itself shows them (before the money set aside by COVERAGE_n_OPENING), so a team sheet that uses MT5's own
    numbers can be compared line by line: raw_equity and raw_closing_balance are only there when something was set aside."""
    row = _steady_shift(acct, row)
    shift = row.get("excluded") or 0.0
    if row.get("ok", True) and row.get("opening_set") and abs(shift) >= 0.005:
        row["raw_equity"] = None if row.get("equity") is None else round(row["equity"] + shift, 2)
        row["raw_closing_balance"] = None if row.get("closing_balance") is None else round(row["closing_balance"] + shift, 2)
    return row


def _steady_shift(acct: dict, row: dict) -> dict:
    """The money set aside by COVERAGE_n_OPENING ("excluded") is a fixed amount for an account. It is worked out on every read as the balance now minus every
    deal since the opening moment minus the opening set, so if MT5 hands over only part of the old deal history on one read it comes out wrong, and it
    would take the equity of every past day with it (SCOPE showed 120,673 instead of 71,674). The amount seen on a read of today is remembered, per account
    and per opening setting; a row whose amount differs from it by more than SHIFT_TOLERANCE gets the remembered one instead, and says so."""
    if not row.get("ok", True) or not row.get("opening_set"):
        return row
    path = store() / "opening_shift" / f"{acct['login']}.json"
    key = _override(acct)
    mem = _read_json(path)
    shift = float(row.get("excluded") or 0.0)
    if mem and mem.get("override") == key:
        keep = float(mem["excluded"])
        if abs(shift - keep) > SHIFT_TOLERANCE:
            if row.get("equity") is not None:
                row["equity"] = round(row["equity"] + shift - keep, 2)
            row["excluded"] = keep
            note = f"the opening shift read {shift:,.2f} this time; the usual {keep:,.2f} is used (MT5 may have given only part of the deal history)"
            if row.get("eod") == "live" and row.get("closing_balance") is not None:
                # today: the balance itself is the real one, only the shift taken off it was wrong. The difference is money that moved without a deal in
                # MT5's history (a withdrawal or deposit it does not list yet): shown as it is, not hidden inside the opening shift.
                row["closing_balance"] = round(row["closing_balance"] + shift - keep, 2)
                note = f"the balance moved by {shift - keep:+,.2f} that no deal in MT5's history explains (a withdrawal or deposit it does not list yet); the usual opening shift {keep:,.2f} is used"
            row["flags"] = flags(row) + [note]
        return row
    if row.get("eod") == "live":                       # first sight of this opening setting, on a read of today: remember it
        _write(path, {"override": key, "excluded": shift, "at": time_module.time()})
    return row


def _read_after_end(row: dict | None, end: date) -> bool:
    """A kept row that was read after the last server day was over holds every deal of it: it never needs reading again. (Server midnight is at its latest
    12 hours after UTC midnight, so with an unknown clock offset the safest end is used.)"""
    if not row or row.get("read_at") is None:
        return False
    offset = row.get("server_utc_offset")
    over = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc) - timedelta(hours=-12 if offset is None else offset)
    return row["read_at"] >= over.timestamp()


def _override(acct: dict) -> str:
    o = acct.get("opening")
    at = acct.get("opening_time")
    return f"{o[0].isoformat()}{' ' + at.strftime('%H:%M') if at else ''}:{o[1]:.2f}" if o else ""


def _folder(start: date, end: date) -> str:
    return start.isoformat() if start == end else f"{start.isoformat()}_{end.isoformat()}"


COLLECTOR_ALIVE_SECONDS = 1800     # the collector counts as running if it finished a round in the last half hour


def collector_age() -> float | None:
    """Seconds since the collector last finished a round, or None if it never did."""
    last = _read_json(store() / "snap" / "last_round.json")
    return time_module.time() - last["at"] if last and "at" in last else None


def ask(start: date, end: date) -> None:
    """The web service cannot start the MT5 program, so it leaves a note for the collector (a scheduled task where MT5 does start) to read these days."""
    _write(store() / "requests" / f"{_folder(start, end)}.json", {"start": start.isoformat(), "end": end.isoformat(), "asked_at": time_module.time()})


def process_requests(api=None, environ=None, now: datetime | None = None) -> str:
    """For the collector: read every period the web page asked for, keep the rows, and take the notes away. Read only."""
    folder = store() / "requests"
    done = 0
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        data = _read_json(f)
        try:
            f.unlink()                                          # first: a period that fails is asked again by the next page view, not read in a loop
        except OSError:
            continue
        try:
            start, end = date.fromisoformat(data["start"]), date.fromisoformat(data["end"])
        except (TypeError, KeyError, ValueError):
            continue
        period_figures(start, end, api=api, environ=environ, refresh=True, now=now)
        done += 1
    return f"{done} period(s) asked for on the page"


def day_figures(day: date, **kw) -> dict:
    """One server day: period_figures(day, day)."""
    return period_figures(day, day, **kw)


def period_figures(start: date, end: date, api=None, environ=None, refresh: bool = False, now: datetime | None = None, ask_collector: bool = False,
                   saved_only: bool = False) -> dict:
    """{"day" (= end), "start", "end", "rows", "totals", "problems", "window"} for the server days start to end (one reading of MT5's deals covers them all).
    A row of a finished period that was read is kept and reused. ask_collector (the web page): while the collector is running, the page does not start MT5
    itself (the web service cannot): it shows what the collector kept and leaves a note for it to read what is missing or old; if the collector is not
    running it tries MT5 itself and leaves the note when that fails. saved_only (a page that must stay quick): never start MT5, only show what the collector kept."""
    accounts, problems = coverage.configured(environ)
    now = now or utc_now()
    day = end
    rows = []
    asked = False
    age = collector_age()
    alive = ask_collector and (saved_only or (age is not None and age < COLLECTOR_ALIVE_SECONDS))
    for acct in accounts:
        cache_file = store() / "rows" / _folder(start, end) / f"{acct['login']}.json"
        cached = _read_json(cache_file)
        if cached and cached.get("override", "") != _override(acct):          # the opening set in .env changed since this row was kept: read it again
            cached = None
        finished = end <= now.date() - timedelta(days=2) or _read_after_end(cached, end)
        fresh = (SNAP_EVERY_SECONDS if alive else ROW_FRESH_SECONDS)
        if cached and not refresh and (finished or time_module.time() - cached.get("read_at", 0) < fresh) and cached.get("version") == 1 and cached.get("eod_rule") == EOD_RULE:
            rows.append(_steady(acct, dict(cached)))
            continue
        r = ({"ok": False, "error": "the collector has been asked to read it"} if alive
             else coverage.read(acct, start, end, api=api, path=coverage.terminal_path(environ)))
        if not r["ok"] and not alive and not ask_collector:
            _write(store() / "errors" / _folder(start, end) / f"{acct['login']}.json", {"error": str(r["error"])[:300], "at": time_module.time()})   # the collector tried and failed: the page says why
        if not r["ok"]:
            if ask_collector and not asked:
                ask(start, end)
                asked = True
            if cached and cached.get("version") == 1:            # MT5 cannot be started from here (the web service): show what the collector saved, and say so
                rows.append(_steady(acct, {**cached, "stale": True, "stale_error": r["error"], "stale_at": datetime.fromtimestamp(cached.get("read_at", 0), tz=timezone.utc)}))
            else:
                tried = _read_json(store() / "errors" / _folder(start, end) / f"{acct['login']}.json") if alive else None
                rows.append({"n": acct["n"], "name": acct["name"], "login": acct["login"], "server": acct["server"], "ok": False, "error": r["error"], "flags": [],
                             "asked": ask_collector, "tried": ({"error": tried["error"], "at": datetime.fromtimestamp(tried["at"], tz=timezone.utc)} if tried and "at" in tried else None)})
            continue
        offset = r["server_utc_offset"]
        today_server = (now + timedelta(hours=offset or 0)).date()
        row = _steady(acct, _row(r, day, today_server))
        row["version"] = 1
        row["eod_rule"] = EOD_RULE
        row["override"] = _override(acct)
        _write(cache_file, row)                                      # kept for a day that is over and, for today, as the last reading
        rows.append(row)
    rows.sort(key=lambda x: (x["name"].lower(), x["login"]))
    return {"day": day, "start": start, "end": end, "rows": rows, "totals": totals(rows), "problems": problems, "window": window_text(start, end, rows),
            "asked": asked, "collector_alive": alive, "collector_minutes": None if age is None else int(age // 60)}


def collect(api=None, environ=None, now: datetime | None = None, if_due: bool = False) -> str:
    """Read MT5 now: first every period the web page asked for, then (unless if_due and the last round was less than ten minutes ago) the rows of today and
    yesterday (server days) and a reading of every account. For a scheduled task that runs where MT5 can start; the web page shows what was kept. Read only."""
    now = now or utc_now()
    out = [process_requests(api=api, environ=environ, now=now)]
    age = collector_age()
    if if_due and age is not None and age < SNAP_EVERY_SECONDS - 90:
        return out[0] + "; the regular round is not due yet"
    for back in (0, 1):
        res = day_figures((now + timedelta(hours=3)).date() - timedelta(days=back), api=api, environ=environ, refresh=True, now=now)
        out.append(f"{res['day']}: {sum(1 for r in res['rows'] if r['ok'] and not r.get('stale'))} read, {sum(1 for r in res['rows'] if not r['ok'] or r.get('stale'))} not read")
    out.append("readings: " + take_snapshots(api=api, environ=environ, force=True))
    from mt5 import abook_sheet
    out.append("clients: " + abook_sheet.save_clients(environ=environ))
    from mt5 import abook_days
    try:
        out.append("A-book records: " + abook_days.auto_records(environ=environ, now=now))
    except Exception as exc:
        out.append(f"A-book records: not kept ({type(exc).__name__})")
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
    known = [r for r in ok if r.get("equity") is not None and r.get("credit") is not None]
    t["credit"] = round(sum(r["credit"] for r in known), 2) if known else None
    t["net_equity"] = round(sum(r["equity"] - r["credit"] for r in known), 2) if known else None      # equity less the credit given: what the LPs really hold
    t["net_equity_accounts"], t["net_equity_missing"] = len(known), len(ok) - len(known)
    t["equity_known"] = round(sum(r["equity"] for r in known), 2) if known else None
    t["flagged"] = sum(1 for r in rows if r.get("flags"))
    return t


def by_lp(rows: list[dict]) -> dict:
    """One line per LP (accounts of the same name are added together, e.g. the two LUNARO accounts), in MT5's own figures (before the money set aside by
    COVERAGE_n_OPENING), for the small box at the top of the LP page: [{"name", "accounts", "balance", "equity", "credit", "floating", "positions", "set_aside"}],
    plus the USD total of the same. A figure that is not known for every account of the LP is None."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("ok"):
            groups.setdefault(r["name"], []).append(r)

    def add(items, key):
        vals = [i[key] for i in items]
        return None if any(v is None for v in vals) else round(sum(vals), 2)

    lines = []
    for name in sorted(groups, key=str.lower):
        g = groups[name]
        view = [{"balance": r.get("raw_closing_balance", r["closing_balance"]), "equity": r.get("raw_equity", r["equity"]), "credit": r.get("credit"),
                 "floating": r.get("floating"), "positions": r.get("positions_count")} for r in g]
        lines.append({"name": name, "accounts": len(g), "currency": g[0]["currency"], **{k: add(view, k) for k in ("balance", "equity", "credit", "floating", "positions")},
                      "set_aside": round(sum(-(r.get("excluded") or 0.0) for r in g if r.get("opening_set")), 2)})
    usd = [l for l in lines if l["currency"] == "USD"]
    total = {k: add(usd, k) for k in ("balance", "equity", "credit", "floating", "positions")} if usd else None
    return {"lines": lines, "total": total}


def per_day(days: list[date], by_day: dict) -> dict:
    """The equity of every LP at the end of each of several days, for the box at the top of the LP page. by_day is {day: rows of that one day}.
    Returns {"days": [...], "lines": [{"name", "values": [equity or None per day, in MT5's own figures]}]}. Read only: nothing is guessed."""
    names = sorted({r["name"] for d in days for r in by_day.get(d, []) if r.get("ok")}, key=str.lower)
    lookups = {d: {l["name"]: l for l in by_lp(by_day.get(d, []))["lines"]} for d in days}
    return {"days": days, "lines": [{"name": n, "values": [lookups[d][n]["equity"] if n in lookups[d] else None for d in days]} for n in names]}


def window_text(start: date, end: date, rows: list[dict]) -> str:
    what = f"MT5 server day {end:%d %b %Y}" if start == end else f"MT5 server days {start:%d %b %Y} to {end:%d %b %Y}"
    base = f"{what}, 00:00:00 to 23:59:59 on each coverage server's own clock."
    offsets = {(r["server_utc_offset"], r["offset_from"]) for r in rows if r["ok"]}
    if not offsets:
        return base
    parts = sorted({("UTC%+d (%s)" % (o, src)) if o is not None else "UTC offset unknown, UTC assumed for picking the end-of-day reading" for o, src in offsets})
    return f"{base} Server clock: {'; '.join(parts)}."
