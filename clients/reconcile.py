"""Compare the CRM's trading accounts with the MT5 accounts export and the MT5 deals history, and list every difference.

Read only: nothing here writes to the database. Inputs are the CSV of the All MT5 accounts page ("Download for finance"), the Deals History
spreadsheet of MT5 Manager, and the CRM's own accounts (from the database, or a CSV of them).
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from core.parsing import spreadsheet_row

CRM_COLUMNS = ("Login", "CRM client ID", "Status", "Currency", "Type", "Name")
CHECKS = {
    2: "In the CRM but not in MT5",
    3: "In MT5 but not in the CRM",
    4: "In the deals file but not in the MT5 accounts file",
    5: "MT5 account with a blank CRM client ID",
    6: "Disabled account",
    7: "No trades in the deals window",
    8: "Status or currency differs",
}
_SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


class ReconcileError(Exception):
    pass


def login_of(text) -> int | None:
    """The account number, spaces around it trimmed. Anything else (a total row, a footer line, an empty cell) is not a login."""
    text = str(text or "").strip()
    return int(text) if text.isascii() and text.isdigit() else None


def _text(path) -> str:
    raw = Path(path).read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):          # PowerShell's ">" writes UTF-16
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig", errors="replace")


def _table(path) -> list[dict]:
    """The rows under the header line that starts with "Login" (lines before it, such as a program's messages, are skipped). Rows without
    an account number, such as the export's total and footer lines, are left out."""
    rows = list(csv.reader(io.StringIO(_text(path), newline="")))
    for n, row in enumerate(rows):
        if row and row[0].strip() == "Login":
            head = [h.strip() for h in row]
            break
    else:
        raise ReconcileError(f"{Path(path).name}: no header line that starts with Login")
    out = []
    for row in rows[n + 1:]:
        login = login_of(row[0]) if row else None
        if login is not None:
            out.append({**{h: (row[i].strip() if i < len(row) else "") for i, h in enumerate(head)}, "Login": login})
    return out


def read_accounts(path) -> tuple[list[dict], str]:
    """(every account row of the MT5 accounts export, the dates it covers as written in its footer)."""
    rows = _table(path)
    missing = {"Type", "Currency", "Status", "CRM client ID", "Name"} - set(rows[0] if rows else {})
    if missing:
        raise ReconcileError(f"{Path(path).name}: no account rows, or missing column(s): {', '.join(sorted(missing))}")
    dates = next((r[1] for r in csv.reader(io.StringIO(_text(path), newline="")) if len(r) > 1 and r[0] == "Dates"), "")
    return rows, dates


def read_crm_csv(path) -> list[dict]:
    rows = _table(path)
    if rows and not {"Status", "Currency", "Type"} <= set(rows[0]):
        raise ReconcileError(f"{Path(path).name}: the CRM file needs the columns {', '.join(CRM_COLUMNS)}")
    return rows


def crm_from_database() -> list[dict]:
    """The accounts stored in the CRM. Only reads."""
    from .models import TradingAccount
    return [{"Login": a.login, "CRM client ID": str(a.client_id), "Status": a.status, "Currency": a.currency, "Type": a.kind,
             "Name": a.client.full_name or a.client.user.username}
            for a in TradingAccount.objects.select_related("client", "client__user").order_by("login")]


def sheet_rows(source, name: str, max_bytes: int = 100_000_000):
    """(row number, {column letter: text}) for each row of the first sheet of an .xlsx file (a path or an open file)."""
    try:
        with zipfile.ZipFile(source) as book:
            names = book.namelist()
            if sum(i.file_size for i in book.infolist()) > max_bytes:
                raise ReconcileError(f"{name}: the file is too big")
            shared = []
            if "xl/sharedStrings.xml" in names:
                shared = ["".join(t.text or "" for t in si.iter(_SHEET + "t"))
                          for si in ElementTree.fromstring(book.read("xl/sharedStrings.xml")).iter(_SHEET + "si")]
            sheets = sorted(n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml"))
            if not sheets:
                raise ReconcileError(f"{name}: no sheet in the file")
            sheet = ElementTree.fromstring(book.read(sheets[0]))
        for row in sheet.iter(_SHEET + "row"):
            cells = {}
            for c in row.findall(_SHEET + "c"):
                value = c.find(_SHEET + "v")
                if c.get("t") == "s" and value is not None:
                    text = shared[int(value.text)]
                elif c.get("t") == "inlineStr":
                    text = "".join(t.text or "" for t in c.iter(_SHEET + "t"))
                else:
                    text = value.text if value is not None else ""
                cells[re.match(r"[A-Z]+", c.get("r", "")).group()] = (text or "").strip()
            yield int(row.get("r", 0)), cells
    except (zipfile.BadZipFile, ElementTree.ParseError, AttributeError, IndexError, ValueError) as exc:
        raise ReconcileError(f"{name}: this is not an Excel (.xlsx) file that can be read") from exc


def read_deals(path) -> tuple[set[int], str, str]:
    """(logins with at least one buy or sell deal, first day, last day) of a Deals History spreadsheet: the login is in column E, the time in
    G and the type in H, under three header rows."""
    logins, days, header = set(), [], ""
    for number, cells in sheet_rows(path, Path(path).name):
        if number == 3:
            header = cells.get("E", "")
        if number < 4:
            continue
        login = login_of(cells.get("E"))
        if login is None or cells.get("H", "").lower() not in ("buy", "sell"):
            continue
        logins.add(login)
        day = cells.get("G", "")[:10]
        if re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", day):
            days.append(day.replace(".", "-"))
    if header != "Login":
        raise ReconcileError(f"{Path(path).name}: column E of row 3 should say Login, it says {header!r}")
    return logins, min(days, default=""), max(days, default="")


def _in_scope(row: dict, demo: bool) -> bool:
    """A real account is Type real and currency USD; demo accounts count only when asked for."""
    kind = row["Type"].strip().lower()
    return row["Currency"].strip().upper() == "USD" and (kind in ("real", "live") or (demo and kind == "demo"))


def compare(accounts: list[dict], crm: list[dict], deal_logins: set[int], demo: bool = False) -> dict:
    mt5_all, crm_all = {r["Login"]: r for r in accounts}, {r["Login"]: r for r in crm}
    mt5 = {k: r for k, r in mt5_all.items() if _in_scope(r, demo)}
    mine = {k: r for k, r in crm_all.items() if _in_scope(r, demo)}

    def line(check, login, detail=""):
        row = mt5_all.get(login) or crm_all.get(login) or {}
        return {"check": check, "login": login, "name": row.get("Name", ""), "status": row.get("Status", ""),
                "client_id": row.get("CRM client ID", ""), "balance": row.get("Balance", ""), "equity": row.get("Equity", ""),
                "trades": row.get("Closed trades", ""), "detail": detail}

    diffs = []
    # a login that both have, but not as a real USD account on one side, is a difference of that account (check 8), not a missing one
    diffs += [line(2, k) for k in sorted(mine) if k not in mt5_all]
    diffs += [line(3, k) for k in sorted(mt5) if k not in crm_all]
    diffs += [line(4, k) for k in sorted(deal_logins - set(mt5_all))]
    diffs += [line(5, k) for k in sorted(mt5) if not mt5[k]["CRM client ID"]]
    diffs += [line(6, k) for k in sorted(mt5) if mt5[k]["Status"].lower() == "disabled"]
    diffs += [line(7, k) for k in sorted(mt5) if k not in deal_logins]
    for k in sorted(set(mt5_all) & set(crm_all)):
        if k not in mt5 and k not in mine:
            continue
        a, b = mt5_all[k], crm_all[k]
        said = [f"{what}: MT5 {a[key] or '-'}, CRM {b[key] or '-'}" for what, key in (("status", "Status"), ("currency", "Currency"))
                if a[key].strip().lower() != b[key].strip().lower()]
        if said:
            diffs.append(line(8, k, "; ".join(said)))
    return {"counts": {"MT5 accounts file": len(mt5), "CRM": len(mine), "Deals file": len(deal_logins)}, "diffs": diffs,
            "per_check": {n: sum(1 for d in diffs if d["check"] == n) for n in CHECKS}}


def _cell(text) -> str:
    return str(text).replace("|", "/").replace("\n", " ").replace("\r", " ")


def report_text(result: dict, *, accounts_name, deals_name, crm_name, deal_days, account_dates, demo) -> str:
    out = ["# CRM and MT5 reconciliation", "", "Read only: nothing was changed in the CRM or on MT5.", "",
           f"- MT5 accounts file: `{accounts_name}`" + (f" ({account_dates})" if account_dates else ""),
           f"- Deals file: `{deals_name}` (buy and sell deals {deal_days[0]} to {deal_days[1]})",
           f"- CRM accounts: `{crm_name}`",
           f"- Counted: real USD accounts{' and demo accounts' if demo else '; demo accounts left out'}.", "",
           "**Dates differ.** The deals file ends on " + (deal_days[1] or "an unknown day") + ", before the accounts file's last day. "
           '"No trades" (check 7) only means no trade inside the deals file\'s dates.', "",
           "## Summary", "", "| Check | What | Count |", "|---|---|---|",
           "| 1 | Logins: " + ", ".join(f"{k} {v}" for k, v in result["counts"].items()) + " | - |"]
    out += [f"| {n} | {what} | {result['per_check'][n]} |" for n, what in CHECKS.items()]
    for n, what in CHECKS.items():
        rows = [d for d in result["diffs"] if d["check"] == n]
        out += ["", f"## {n}. {what} ({len(rows)})", ""]
        if rows:
            out += ["| Login | Name | Status | CRM client ID | Detail |", "|---|---|---|---|---|"]
            out += [f"| {d['login']} | {_cell(d['name'])} | {_cell(d['status'])} | {_cell(d['client_id'])} | {_cell(d['detail'])} |" for d in rows]
        else:
            out.append("None.")
    return "\n".join(out) + "\n"


def write_csv(path, head, rows) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerows(spreadsheet_row(r) for r in rows)
