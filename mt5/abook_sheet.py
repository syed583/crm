"""The A-book sheet, made by the CRM: the same two tables the team keeps by hand (CLIENT SIDE: credit, equity and client balance of the clients each LP
covers; LP SIDE: credit, equity, investment and total of each LP), for one day, and the net profit. Read only; nothing is sent anywhere.

Client side: each client account is given to an LP by the first part of its MT5 group's name (real\\SN\\... is "SN") through COVERAGE_CLIENT_GROUPS in .env
(default below). The CRM keeps only the latest equity and credit of a client account, so the collector saves one reading of the sums per LP about every
10 minutes (files in coverage_eod/clients_snap); a past day is the first reading in the 15 minutes after that day's server midnight, like the LP side.
There is no history before the first saved reading: such a day says "not kept yet", it is never guessed.
LP side: MT5's own equity and credit from coverage_eod; the investment is what the team states (LP_INVESTMENT in .env): it is a figure of the team's, not
something MT5 reports. Without it the total of that LP is left empty."""

from __future__ import annotations

import calendar
import os
import time as time_module
from datetime import date, datetime, time, timedelta, timezone

from mt5 import coverage_eod
from mt5.coverage_eod import AFTER_END_WINDOW, KEEP_DAYS, SNAP_EVERY_SECONDS, _read_json, _write, day_end_utc, store

# Found by adding up MT5's daily reports of 23 Dec 2026 against the team's sheet: every line matches to the cent (credit and equity). A token is a group code
# (+mixed also takes its mixed A/B groups), a whole group name (taken in whatever book it is in), or !LOGIN (a login the sheet leaves out).
DEFAULT_GROUPS = (r"LUNARO=SN;VOG=PR+mixed;MP=MX+mixed,real\MX\AMPM\MX-AMPM-USD-B,!250153;SCOPE=SC+mixed;SGFX=;"
                  r"B2B=BB+mixed,BP+mixed,real\SC\SC-A\SC-FUTURES-USD-A")
DEFAULT_CLIENT_OFFSET = 2
# the LP side of the sheet, in the team's order: (label, a word of the coverage account's name). B2B is the PrimeXM account, not an MT5 coverage account.
LP_ROWS = [("LUNARO", "LUNARO"), ("VOG", "VOG"), ("MP", "MONEYPLANT"), ("SCOPE", "SCOPE"), ("SGFX", "SGFX"), ("B2B", None)]


def parse_groups(text: str | None) -> list[tuple[str, list[tuple[str, bool]]]]:
    """"LUNARO=SN;VOG=PR+mixed;MP=MX,BB" -> [("LUNARO", [("SN", False)]), ("VOG", [("PR", True)]), ("MP", [("MX", False), ("BB", False)])].
    A token is a group code (the part after "real\\": SN, PR ...) taking the A-book groups of it, "+mixed" adds its mixed A/B groups; a token with a backslash is
    one whole group name, taken in whatever book it is."""
    out = []
    for part in (text or DEFAULT_GROUPS).split(";"):
        if "=" not in part:
            continue
        label, tokens = part.split("=", 1)
        label = label.strip()
        items = []
        for t in tokens.split(","):
            t = t.strip()
            if t:
                items.append((t[:-6], True) if t.lower().endswith("+mixed") else (t, False))
        if label:                          # a label with nothing after the = is a line of zeros (SGFX has no clients)
            out.append((label, items))
    return out


def _groups(environ=None):
    env = os.environ if environ is None else environ
    return parse_groups(env.get("COVERAGE_CLIENT_GROUPS"))


def _code(group_name: str) -> str:
    parts = group_name.split("\\")
    return parts[1] if len(parts) > 1 else parts[0]


def client_lines_now(environ=None) -> dict:
    """Every real, enabled USD login on the MT5 server (the rows of the All MT5 accounts page, read through the Manager API and cached for a minute: CRM clients
    and MT5-only accounts alike), added up per LP: {"lines": {label: {accounts, credit, equity, balance}}, "other": {...}, "oldest_sync", "newest_sync"} (the two
    are the moment of the reading). other = A-book accounts whose group no LP is given to (shown, never hidden). balance = equity - credit, as on the sheet."""
    from clients.views_staff import _is_real, _mt5_users_rows
    data = _mt5_users_rows()
    syncs = [data["at"]] if data.get("at") else []
    counted = [a for a in data["rows"] if _is_real(a) and a["status"] == "active" and a["currency"] == "USD" and a["equity"] is not None]
    lines, other = sum_by_lp(counted, _groups(environ))
    return {"lines": lines, "other": other, "oldest_sync": min(syncs) if syncs else None, "newest_sync": max(syncs) if syncs else None}


def sum_by_lp(accounts, config) -> tuple[dict, dict]:
    """Add accounts (dicts with group, book, credit, equity) up per LP by the group rules of `config` (see parse_groups): ({label: {accounts, credit, equity,
    balance}}, other) where other = A-book accounts of a group no LP is given to. balance = equity - credit."""
    lines = {label: {"accounts": 0, "credit": 0.0, "equity": 0.0} for label, _ in config}
    other = {"accounts": 0, "credit": 0.0, "equity": 0.0}
    left = excluded_logins(config)
    left_out = {"accounts": 0, "credit": 0.0, "equity": 0.0}
    for a in accounts:
        name, code, book = a["group"], _code(a["group"]), a["book"]
        if a.get("login") in left:
            left_out["accounts"] += 1
            left_out["credit"] += a["credit"] or 0.0
            left_out["equity"] += a["equity"]
            continue
        target = None
        for label, tokens in config:
            if any((t == name) if "\\" in t else (not t.startswith("!") and t.lower() == code.lower() and (book == "A" or (mixed and book == "mixed"))) for t, mixed in tokens):
                target = lines[label]
                break
        if target is None:
            if book != "A":
                continue
            target = other
        target["accounts"] += 1
        target["credit"] += a["credit"] or 0.0
        target["equity"] += a["equity"]
    for d in (*lines.values(), other):
        d["credit"], d["equity"] = round(d["credit"], 2), round(d["equity"], 2)
        d["balance"] = round(d["equity"] - d["credit"], 2)
    other["left_out"] = {**left_out, "credit": round(left_out["credit"], 2), "equity": round(left_out["equity"], 2), "logins": sorted(left)}
    return lines, other


def excluded_logins(config) -> set:
    """The logins the sheet leaves out (!LOGIN tokens)."""
    out = set()
    for _label, tokens in config:
        for t, _mixed in tokens:
            if t.startswith("!") and t[1:].isdigit():
                out.add(int(t[1:]))
    return out


def latest_reports(reports, day: date) -> dict:
    """{login: its newest daily report stamped on or before `day` (UTC date of the report time)}. MT5 writes a new report only for an account that had something
    to report, so an account with no report on the day itself still stands as in its last one."""
    best = {}
    for d in reports:
        if datetime.fromtimestamp(d.time, tz=timezone.utc).date() <= day and (d.login not in best or d.time > best[d.login].time):
            best[d.login] = d
    return best


def from_daily_reports(reports, users, day: date, environ=None) -> tuple[dict, dict]:
    """The client side at a past day's close from MT5's own daily reports (credit and equity of each login at that close; an account's last report up to that
    day). users = the rows of the All MT5 accounts page: they say which logins are real, enabled USD accounts now and in which group/book; a login that is no
    longer on the server is left out. Returns (per LP, other)."""
    from clients.views_staff import _is_real
    mine = {u["login"]: u for u in users if _is_real(u) and u["status"] == "active" and u["currency"] == "USD"}
    accounts = [{"login": l, "group": mine[l]["group"], "book": mine[l]["book"], "credit": d.credit, "equity": d.equity} for l, d in latest_reports(reports, day).items() if l in mine]
    return sum_by_lp(accounts, _groups(environ))


def save_clients(environ=None, force: bool = False, now: datetime | None = None) -> str:
    """Keep one reading of the per-LP sums (for the collector's round); skipped when the last one is under 8.5 minutes old. Never raises: the LP readings come first."""
    try:
        now = now or coverage_eod.utc_now()
        marker = store() / "clients_snap" / "last_round.json"
        last = _read_json(marker)
        if not force and last and time_module.time() - last.get("at", 0) < SNAP_EVERY_SECONDS - 90:
            return "read a few minutes ago"
        cur = client_lines_now(environ)
        _write(store() / "clients_snap" / f"{now:%Y%m%dT%H%M%S}.json", {"taken_at": now.timestamp(), "lines": cur["lines"], "other": cur["other"],
                                                                         "newest_sync": cur["newest_sync"].timestamp() if cur["newest_sync"] else None,
                                                                         "config": os.environ.get("COVERAGE_CLIENT_GROUPS", "") if environ is None else environ.get("COVERAGE_CLIENT_GROUPS", "")})
        _write(marker, {"at": time_module.time()})
        limit = time_module.time() - KEEP_DAYS * 86400
        for f in (store() / "clients_snap").glob("2*.json"):
            if f.stat().st_mtime < limit:
                f.unlink(missing_ok=True)
        return "saved"
    except Exception as exc:                                  # the database may be unreachable from the collector: say so, keep the LP readings
        return f"not saved ({type(exc).__name__})"


def client_offset(environ=None) -> int:
    env = os.environ if environ is None else environ
    try:
        return int(env.get("COVERAGE_CLIENT_SERVER_UTC_OFFSET", DEFAULT_CLIENT_OFFSET))
    except ValueError:
        return DEFAULT_CLIENT_OFFSET


BACK_DAYS = 60                  # how far back an account's last daily report is looked for


def _ts(d: date, t: time) -> int:
    return calendar.timegm(datetime.combine(d, t, tzinfo=timezone.utc).utctimetuple())


def from_reports(day: date, environ=None, fresh: bool = False) -> dict | None:
    """The client side at the close of a past `day` from MT5's own daily reports (read through the Manager API like the All MT5 accounts page), kept in a file once
    the day's own reports are in (a past day never changes). missing = real A-book/mixed logins that have no report in the last 60 days: not in the lines, said
    on the page. None when MT5 has no reports for it."""
    env = os.environ if environ is None else environ
    key = env.get("COVERAGE_CLIENT_GROUPS") or DEFAULT_GROUPS           # the rule actually in use: a change of the built-in rule must not reuse a kept day
    cache = store() / "clients_day" / f"{day.isoformat()}.json"
    kept = None if fresh else _read_json(cache)
    if kept and kept.get("config") == key:
        return {"lines": kept["lines"], "other": kept["other"], "missing": kept["missing"], "at": day_end_utc(day, client_offset(environ)), "live": False, "source": "reports"}
    from clients.views_staff import _is_real, _mt5_users_rows
    from mt5.manager_service import get_manager_service
    users = _mt5_users_rows()["rows"]
    with get_manager_service() as svc:
        reports = svc.daily_reports("*", _ts(day - timedelta(days=BACK_DAYS), time.min), _ts(day + timedelta(days=1), time.max))
    if not reports:
        return None
    latest = latest_reports(reports, day)
    on_day = sum(1 for d in latest.values() if datetime.fromtimestamp(d.time, tz=timezone.utc).date() == day)
    lines, other = from_daily_reports(reports, users, day, environ)
    left = excluded_logins(_groups(environ))
    none = [u for u in users if _is_real(u) and u["status"] == "active" and u["currency"] == "USD" and u["login"] not in latest and u["book"] in ("A", "mixed") and u["login"] not in left]
    missing = {"accounts": len(none), "credit": round(sum(u["credit"] or 0.0 for u in none), 2), "equity": round(sum(u["equity"] or 0.0 for u in none), 2)}
    if on_day and not fresh:                                # the day's own reports are in: it will not change
        _write(cache, {"config": key, "lines": lines, "other": other, "missing": missing, "on_day": on_day, "at": time_module.time()})
    return {"lines": lines, "other": other, "missing": missing, "at": day_end_utc(day, client_offset(environ)), "live": False, "source": "reports"}


def client_for(day: date, environ=None, now: datetime | None = None, fresh: bool = False) -> dict | None:
    """The client figures that stand for the end of `day`. Today: the figures now. A past day: MT5's own daily reports; if MT5 has none (or cannot be read), the
    reading the collector saved (the first one in the 15 minutes after the server midnight, else the last before it). None when nothing is known."""
    now = now or coverage_eod.utc_now()
    offset = client_offset(environ)
    if day >= (now + timedelta(hours=offset)).date():
        cur = client_lines_now(environ)
        return {**cur, "at": now, "live": True}
    try:
        from_mt5 = from_reports(day, environ, fresh=fresh)
    except Exception:                                      # MT5 cannot be read from here just now: the saved readings are the fallback
        from_mt5 = None
    if from_mt5:
        return from_mt5
    folder = store() / "clients_snap"
    if not folder.is_dir():
        return None
    end = day_end_utc(day, offset)
    before = after = None
    for f in folder.glob("2*.json"):
        data = _read_json(f)
        if not data or "taken_at" not in data:
            continue
        taken = datetime.fromtimestamp(data["taken_at"], tz=timezone.utc)
        if end - timedelta(hours=24) <= taken <= end and (before is None or taken > before[0]):
            before = (taken, data)
        elif end < taken <= end + AFTER_END_WINDOW and (after is None or taken < after[0]):
            after = (taken, data)
    best = after or before
    if not best:
        return None
    taken, data = best
    return {"lines": data["lines"], "other": data["other"], "at": taken, "live": False, "newest_sync": datetime.fromtimestamp(data["newest_sync"], tz=timezone.utc) if data.get("newest_sync") else None}


def parse_investment(text: str | None) -> dict:
    """"LUNARO=500000;VOG=20000" -> {"LUNARO": 500000.0, "VOG": 20000.0}."""
    out = {}
    for part in (text or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            try:
                out[k.strip().upper()] = float(v.replace(",", "").strip())
            except ValueError:
                pass
    return out


def _inputs_file(day: date):
    return store() / "abook_inputs" / f"{day.isoformat()}.json"


def inputs_for(day: date, environ=None) -> dict:
    """The figures the team states for the LP side of `day`: investment and credit per LP. What was saved for that day; else what was saved on the nearest
    earlier day (they carry on until changed); else LP_INVESTMENT in .env. credit: only the LPs where the team's credit differs from MT5's (the rest use MT5's).
    saved_on: the day the figures come from (None = .env)."""
    env = os.environ if environ is None else environ
    own = _read_json(_inputs_file(day))
    if own and "investment" in own:
        return {"investment": own["investment"], "credit": own.get("credit", {}), "saved_on": day, "by": own.get("inputs_by"), "at": _dt(own.get("inputs_at"))}
    folder = store() / "abook_inputs"
    earlier = sorted((f for f in folder.glob("2*.json") if f.stem < day.isoformat()), reverse=True) if folder.exists() else []
    for f in earlier:
        data = _read_json(f)
        if data and "investment" in data:
            return {"investment": data["investment"], "credit": data.get("credit", {}), "saved_on": date.fromisoformat(f.stem), "by": data.get("inputs_by"), "at": _dt(data.get("inputs_at"))}
    return {"investment": parse_investment(env.get("LP_INVESTMENT")), "credit": {}, "saved_on": None, "by": None, "at": None}


def _dt(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc) if ts else None


def save_inputs(day: date, investment: dict, credit: dict, by: str | None = None) -> None:
    """Keep the team's investment and credit per LP for `day` (and the days after it, until changed). A blank figure is not kept."""
    path = _inputs_file(day)
    data = _read_json(path) or {}
    data["investment"] = {k: round(float(v), 2) for k, v in investment.items() if v is not None}
    data["credit"] = {k: round(float(v), 2) for k, v in credit.items() if v is not None}
    data["inputs_at"] = time_module.time()
    data["inputs_by"] = by
    _write(path, data)


def lp_side(day: date, rows: list[dict], b2b: dict | None, environ=None) -> dict:
    """The LP side of the sheet from the coverage rows of `day` (MT5's own equity) and the PrimeXM line (B2B). Each line: label, credit, equity, investment, total
    (equity - credit - investment, only when the investment is stated). Investment (and a credit that differs from MT5's) are the team's figures: inputs_for."""
    env = os.environ if environ is None else environ
    stated = inputs_for(day, environ)
    invest = {k.upper(): v for k, v in stated["investment"].items()}
    credit_set = {k.upper(): v for k, v in stated["credit"].items()}
    mine = {l["name"]: l for l in coverage_eod.by_lp(rows)["lines"]}
    lines = []
    for label, word in LP_ROWS:
        if word:
            hit = [l for n, l in mine.items() if word in n.upper()]
            credit, equity = (hit[0]["credit"], hit[0]["equity"]) if hit else (None, None)
        else:
            equity = b2b["closing_balance"] if b2b and b2b.get("ok") else None
            credit = 0.0 if equity is not None else None
        if label.upper() in credit_set and equity is not None:
            credit = credit_set[label.upper()]
        inv = invest.get(label)
        total = round(equity - (credit or 0.0) - inv, 2) if equity is not None and inv is not None else None
        lines.append({"label": label, "credit": credit, "equity": equity, "investment": inv, "total": total})
    def add(key):
        vals = [l[key] for l in lines]
        return None if any(v is None for v in vals) else round(sum(vals), 2)
    return {"lines": lines, "total": {k: add(k) for k in ("credit", "equity", "investment", "total")}, "saved_on": stated["saved_on"], "by": stated.get("by"), "at": stated.get("at")}


def client_side(reading: dict | None) -> dict | None:
    if not reading:
        return None
    lines = [{"label": k, **v} for k, v in reading["lines"].items()]
    total = {k: round(sum(l[k] for l in lines), 2) for k in ("accounts", "credit", "equity", "balance")}
    return {"lines": lines, "total": total, "other": reading["other"], "at": reading["at"], "live": reading["live"], "source": reading.get("source", "live" if reading["live"] else "saved"),
            "missing": reading.get("missing")}


def pending_for(day: date) -> float | None:
    """The pending withdrawals the team enters for a day (the sheet's "Pending Withdrawal"). The CRM does not know them: its own pending list is only the
    requests made in the CRM. None when nothing was entered."""
    data = _read_json(_inputs_file(day))
    return None if not data or data.get("pending_withdrawal") is None else float(data["pending_withdrawal"])


def pending_info(day: date) -> dict:
    """The pending withdrawal of a day with who entered it and when (by/at None when unknown)."""
    data = _read_json(_inputs_file(day)) or {}
    return {"amount": None if data.get("pending_withdrawal") is None else float(data["pending_withdrawal"]), "by": data.get("pending_by"), "at": _dt(data.get("at"))}


def save_pending(day: date, amount: float | None, by: str | None = None) -> None:
    """Keep (or, with None, clear) the pending withdrawals of a day. Only the amount and the time are kept."""
    path = _inputs_file(day)
    data = _read_json(path) or {}
    if amount is None:
        data.pop("pending_withdrawal", None)
    else:
        data["pending_withdrawal"] = round(float(amount), 2)
        data["at"] = time_module.time()
        data["pending_by"] = by
    if amount is None:
        data.pop("pending_by", None)
    if data:
        _write(path, data)
    else:
        path.unlink(missing_ok=True)


def company_pl(net: float | None, pending: float | None) -> float | None:
    """The sheet's last green cell: net profit less the pending withdrawals (66,435.97 - 50,425.47 = 16,010.50)."""
    return None if net is None or pending is None else round(net - pending, 2)


def net_reason(lp: dict, clients: dict | None) -> str:
    """Why the net profit is not known, in plain words (empty when it is known)."""
    if not clients:
        return "the client side is not kept for this day"
    lacking = [l["label"] for l in lp["lines"] if l["total"] is None]
    if not lacking:
        return ""
    no_equity = [l["label"] for l in lp["lines"] if l["equity"] is None]
    no_invest = [l["label"] for l in lp["lines"] if l["investment"] is None]
    parts = []
    if no_equity:
        parts.append("no closing figure yet for " + ", ".join(no_equity) + (" (the PrimeXM day closes at 22:00 UTC)" if "B2B" in no_equity else ""))
    if no_invest:
        parts.append("no investment set (LP_INVESTMENT in .env) for " + ", ".join(no_invest))
    return "; ".join(parts)


def net_profit(lp: dict, clients: dict | None) -> float | None:
    """LP total less the clients' total balance (what the sheet calls NET PROFIT)."""
    if not clients or lp["total"]["total"] is None:
        return None
    return round(lp["total"]["total"] - clients["total"]["balance"], 2)
