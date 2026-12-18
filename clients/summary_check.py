"""Commission, swap and fees of the All MT5 accounts page against MT5 Manager's Summary report.

The page adds them up from the buy and sell deals; the Summary report is MT5's own total for each account. The staff member picks the
report file (.xlsx) on the page. It is read in memory and not kept, and nothing is changed: this only shows where the two differ."""

from __future__ import annotations

import re
from datetime import date
from fnmatch import fnmatchcase

from .reconcile import ReconcileError, login_of, sheet_rows

FIELDS = (("commission", "Commission", "Commission"), ("swap", "Swap", "Swap"), ("fees", "Fees", "Fee"))     # key, on screen, column of the report
THRESHOLD = 0.50        # an account is flagged when the two figures are further apart than this
FLAGS = {"commission": "Needs review: commission vs other entry", "swap": "Needs review: swap", "fees": "Needs review: fees"}
NOTES = {"commission": "Confirm in MT5 deal history whether this is a commission charge or a correction."}
NAMED_IN_OTHER = 5      # beyond this many accounts, the note by the "Other" total gives one sum
MAX_UPLOAD = 5_000_000
MAX_DAYS = 366


def _amount(text: str, name: str) -> float:
    text = (text or "").replace(" ", "").replace("\u00a0", "")
    try:
        return float(text or 0)
    except ValueError:
        raise ReconcileError(f"{name}: {text!r} is not a number")


def read_summary(source, name: str) -> dict:
    """{"mask", "start", "end", "accounts": {login: {"name", "commission", "swap", "fees"}}} of a Summary report. USD lines only."""
    title, columns, accounts = None, {}, {}
    for _, cells in sheet_rows(source, name, max_bytes=50_000_000):
        if not columns:
            found = re.search(r"for '([^']*)' from '(\d{4})\.(\d\d)\.(\d\d)' to '(\d{4})\.(\d\d)\.(\d\d)'", cells.get("A", ""))
            if found:
                title = found
            elif cells.get("A") == "Login":
                columns = {text: col for col, text in cells.items() if text}
            continue
        login = login_of(cells.get("A"))
        if login is None or ("CCY" in columns and cells.get(columns["CCY"], "").upper() != "USD"):
            continue
        accounts[login] = {"name": cells.get(columns.get("Name", ""), ""),
                           **{key: _amount(cells.get(columns.get(heading, ""), ""), name) for key, _, heading in FIELDS}}
    missing = [heading for _, _, heading in FIELDS if heading not in columns]
    if title is None or missing:
        raise ReconcileError(f"{name}: this is not an MT5 Summary report (it needs the dates line and the columns Login, Commission, Fee and Swap)")
    try:
        start, end = date(*map(int, title.group(2, 3, 4))), date(*map(int, title.group(5, 6, 7)))
    except ValueError:
        raise ReconcileError(f"{name}: the dates in the report cannot be read")
    if not 0 <= (end - start).days < MAX_DAYS:
        raise ReconcileError(f"{name}: the report may cover at most {MAX_DAYS} days")
    return {"mask": title.group(1), "start": start, "end": end, "accounts": accounts}


def in_mask(group: str, mask: str) -> bool:
    """Is the group in MT5's group mask, such as "real*" or "real*,!real\\\\test*"?"""
    parts = [p.strip().lower() for p in mask.split(",") if p.strip()]
    match = lambda pattern: fnmatchcase(group.lower(), pattern.replace("[", "[[]"))
    return any(match(p) for p in parts if not p.startswith("!")) and not any(match(p[1:]) for p in parts if p.startswith("!"))


def compare(summary: dict, page: dict, names: dict) -> dict:
    """summary and page: {login: {"commission", "swap", "fees"}}. The accounts compared are those of both. Flags and totals only."""
    logins = sorted(set(summary) | set(page))
    rows, totals = [], []
    for key, label, _ in FIELDS:
        ours = {n: round(page.get(n, {}).get(key, 0.0), 2) for n in logins}
        theirs = {n: round(summary.get(n, {}).get(key, 0.0), 2) for n in logins}
        flagged = []
        for n in logins:
            diff = round(ours[n] - theirs[n], 2)
            if abs(diff) > THRESHOLD:
                flagged.append({"login": n, "name": summary.get(n, {}).get("name") or names.get(n, ""), "key": key, "flag": FLAGS[key],
                                "note": NOTES.get(key, ""), "mt5": ours[n], "summary": theirs[n], "diff": diff})
        total_ours, total_theirs = round(sum(ours.values()), 2), round(sum(theirs.values()), 2)
        total, listed = round(total_ours - total_theirs, 2), round(sum(r["diff"] for r in flagged), 2)
        totals.append({"key": key, "what": label, "mt5": total_ours, "summary": total_theirs, "diff": total, "flagged": listed,
                       "rest": round(total - listed, 2)})          # "rest": differences too small to flag, added together
        rows += sorted(flagged, key=lambda r: (-abs(r["diff"]), r["login"]))
    return {"rows": rows, "totals": totals, "accounts": len(logins), "threshold": THRESHOLD}


def logins(report_accounts: dict, table_rows: list, left_out: list) -> dict:
    """The accounts of the Summary report against the lines of the settlement table. Nothing is hidden: an account only in the report says why the table
    does not have it (the page's own list of left-out accounts), and an account only in the table is shown with its figures."""
    table = {x["login"]: x for x in table_rows}
    out = {x["login"]: x for x in left_out}
    only_report = [{"login": n, "name": report_accounts[n]["name"], "reason": out[n]["reason"] if n in out else "this login is not on the MT5 server's account list read by this page"}
                   for n in sorted(set(report_accounts) - set(table))]
    only_table = [{k: x[k] for k in ("login", "name", "book", "group", "deposits", "withdrawals", "gross", "swap", "commission", "lots", "open", "close", "result")}
                  for n, x in sorted(table.items()) if n not in report_accounts]
    return {"report": len(report_accounts), "table": len(table), "both": len(set(report_accounts) & set(table)), "only_report": only_report, "only_table": only_table,
            "match": not only_report and not only_table}


def other_notes(result: dict, shown: set) -> list[str]:
    """The lines by the page's "Other" total: the flagged commission amounts that total holds. shown: the logins the total counts.
    The amounts stay in "Other" until someone has looked at them; nothing is moved."""
    held = [r for r in result["rows"] if r["key"] == "commission" and r["login"] in shown]
    if len(held) > NAMED_IN_OTHER:
        return [f"Includes {abs(sum(r['diff'] for r in held)):,.2f} for {len(held)} logins pending review."]
    return [f"Includes {abs(r['diff']):,.2f} for login {r['login']} pending review." for r in held]


def open_report(upload) -> tuple[dict | None, str]:
    """(the picked report, "") or (None, why it cannot be used)."""
    if upload is None:
        return None, "Choose the MT5 Summary report (.xlsx) first."
    if upload.size > MAX_UPLOAD:
        return None, "That file is too big for a Summary report."
    try:
        return {**read_summary(upload, upload.name), "file": upload.name}, ""
    except ReconcileError as exc:
        return None, str(exc)


def check(report: dict, data: dict) -> dict:
    """What the page shows for a report: the comparison, or {"error": why not}. data: the page's account rows as read from MT5."""
    from mt5.period import figures
    found, error = figures(report["start"], report["end"], until=data.get("server_now"))
    if error:
        return {"error": f"Could not read MT5's deal records now: {error}"}
    nothing = {key: 0.0 for key, _, _ in FIELDS}
    names = {r["login"]: r["name"] for r in data["rows"]}
    # the page's side: the accounts of the report, and every other account of the same groups that has any of these figures
    wanted = set(report["accounts"]) | {r["login"] for r in data["rows"] if r["currency"] == "USD" and in_mask(r["group"], report["mask"])
                                        and any(found.get(r["login"], nothing)[key] for key in nothing)}
    page = {n: found.get(n, nothing) for n in wanted}
    return {**compare(report["accounts"], page, names), **{k: report[k] for k in ("file", "mask", "start", "end")}}
