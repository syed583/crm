"""The Settlement page's Group sheet: the manual Excel sheet (Trade ID, Group, P&L, Deposit, company sharing, client / partner sharing) made from MT5.

Read only. Nothing here settles, sends to MT5 or moves money; saving a sheet only stores a copy of what is on the screen.

One formula per column, the same for every row (P = profit and loss of the period, D = deposits of the period, S = our sharing %):
    company sharing P&L              = P * S / 100
    company sharing in deposit       = D * S / 100
    client / partner sharing P&L     = P - company sharing P&L
    client / partner sharing deposit = D - company sharing in deposit
Figures are exact Decimals and are rounded to 2 decimals only when shown or written to a file, never in a row or in the totals. A group with no split
set, and no % typed, has no sharing: the four sharing columns are empty (never a default 50 %).
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import transaction

from . import group_settlement
from .models import SheetSnapshot

COLUMNS = (("login", "Trade ID"), ("group", "Group"), ("pl", "Profit and loss"), ("deposit", "Deposit"),
           ("co_pl", "Company sharing P&L"), ("co_dep", "Company sharing in deposit"),
           ("cl_pl", "Client / partner sharing P&L"), ("cl_dep", "Client / partner sharing in deposit"))
NUMBERS = ("pl", "deposit", "co_pl", "co_dep", "cl_pl", "cl_dep")
HUNDRED = Decimal(100)


def to_decimal(value) -> Decimal:
    """A money value as an exact Decimal. Text such as "00" or an empty cell is 0 (used when reading a workbook); a float is taken from its shortest text,
    so 0.1 stays 0.1."""
    if value is None:
        return Decimal(0)
    if isinstance(value, Decimal):
        return value
    text = str(value).strip().replace(",", "")
    if text in ("", "-"):
        return Decimal(0)
    try:
        return Decimal(text)
    except InvalidOperation:
        return Decimal(0)


def parse_pct(text) -> Decimal | None:
    """Our sharing % typed by the desk: 0 to 100, or None when empty or not a number."""
    t = str(text if text is not None else "").strip().replace("%", "")
    if not t:
        return None
    try:
        n = Decimal(t)
    except InvalidOperation:
        return None
    return n if Decimal(0) <= n <= HUNDRED else None


def row_figures(pl, deposit, pct: Decimal | None) -> dict:
    """The six numbers of one row from its profit and loss, its deposit and our sharing % (see the formulas at the top)."""
    p, d = to_decimal(pl), to_decimal(deposit)
    out = {"pl": p, "deposit": d, "co_pl": None, "co_dep": None, "cl_pl": None, "cl_dep": None}
    if pct is not None:
        out["co_pl"] = p * pct / HUNDRED
        out["co_dep"] = d * pct / HUNDRED
        out["cl_pl"] = p - out["co_pl"]
        out["cl_dep"] = d - out["co_dep"]
    return out


def totals_of(rows: list[dict]) -> dict:
    """The sum of every numeric column. A sharing column with no sharing has no total."""
    out = {}
    for k in NUMBERS:
        values = [r[k] for r in rows]
        out[k] = None if any(v is None for v in values) else sum(values, Decimal(0))
    return out


def build(group: str, start: date, end: date, pct_text=None) -> dict:
    """The sheet for a group and dates. {"error": sentence} when something cannot be read. pct_text is the % the desk typed; empty means the group's own
    split (ours = 100 - client / partner %), and when there is none either, no sharing."""
    got = group_settlement.group_accounts(group, limit=None)
    if got["error"]:
        return {"error": got["error"]}
    figures, error = group_settlement.period_figures(start, end)
    if error:
        return {"error": f"Profit and loss and deposits could not be read: {error}"}
    share = group_settlement.group_sharing(group)
    typed = parse_pct(pct_text)
    if typed is not None:
        pct, source = typed, "typed"
    elif share["our_pct"] is not None:
        pct, source = Decimal(share["our_pct"]), "split"
    else:
        pct, source = None, "none"
    rows = []
    for a in got["accounts"]:
        mine = figures.get(a["login"], {"pl": 0.0, "deposit": 0.0})
        row = row_figures(repr(mine["pl"]), repr(mine["deposit"]), pct)
        row.update(login=a["login"], group=a["group"], demo=a["demo"])
        rows.append(row)
    return {"error": "", "group": group, "start": start, "end": end, "pct": pct, "pct_source": source, "split": share["split"],
            "rows": rows, "totals": totals_of(rows)}


def text(value) -> str | None:
    """A figure for the screen: the exact value rounded half-up to 2 decimals, with thousands commas; None stays None. This is the only place a figure is rounded."""
    if value is None:
        return None
    q = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{(q if q != 0 else Decimal('0.00')):,.2f}"


def as_json(sheet: dict) -> dict:
    """The sheet for the page: figures as exact strings (the page rounds them for display)."""
    if sheet.get("error"):
        return {"error": sheet["error"]}
    exact = lambda v: None if v is None else format(v, "f")                                      # noqa: E731
    return {"error": "", "group": sheet["group"], "from": sheet["start"].isoformat(), "to": sheet["end"].isoformat(),
            "pct": exact(sheet["pct"]), "pct_source": sheet["pct_source"], "split": sheet["split"],
            "rows": [{"login": r["login"], "group": r["group"], "demo": r["demo"], **{k: exact(r[k]) for k in NUMBERS}, "show": {k: text(r[k]) for k in NUMBERS}}
                     for r in sheet["rows"]],
            "totals": {k: exact(v) for k, v in sheet["totals"].items()}, "totals_show": {k: text(v) for k, v in sheet["totals"].items()}}


def save_snapshot(sheet: dict, user) -> SheetSnapshot:
    """Keeps this group in THE one saved sheet: the group's section is replaced by the sheet as it is now (a second save of the same group does not add a
    second copy). Only writes the saved-sheet row of this group; nothing else is touched."""
    data = as_json(sheet)
    with transaction.atomic():
        SheetSnapshot.objects.filter(group_name=sheet["group"]).delete()
        return SheetSnapshot.objects.create(group_name=sheet["group"], start=sheet["start"], end=sheet["end"], actor=user,
                                            our_pct=None if sheet["pct"] is None else sheet["pct"].quantize(Decimal("0.01")), rows=data["rows"], totals=data["totals"])


# ---------------------------------------------------------------- the one saved sheet: every saved group together

def saved_groups() -> list[SheetSnapshot]:
    """The saved sections, one per group (the newest save of a group if older copies are still there), by group name."""
    seen, out = set(), []
    for snap in SheetSnapshot.objects.order_by("-created_at", "-pk"):
        if snap.group_name not in seen:
            seen.add(snap.group_name)
            out.append(snap)
    return sorted(out, key=lambda x: x.group_name.lower())


def _section(snap: SheetSnapshot) -> dict:
    """One saved group worked out again from its saved profit and loss and deposits with its saved sharing % (no MT5 read)."""
    pct = snap.our_pct
    rows = []
    for r in snap.rows:
        rows.append({"login": r["login"], "group": snap.group_name, "demo": bool(r.get("demo")), **row_figures(r["pl"], r["deposit"], pct)})
    rows.sort(key=lambda r: r["login"])
    return {"group": snap.group_name, "start": snap.start, "end": snap.end, "pct": pct, "saved": snap.created_at, "rows": rows, "totals": totals_of(rows)}


def saved_sheet() -> dict:
    """{"groups": [...], "totals": the sums over every row of every group; a sharing total is empty while a group has no sharing %}."""
    groups = [_section(s) for s in saved_groups()]
    return {"groups": groups, "totals": totals_of([r for g in groups for r in g["rows"]]), "missing_pct": sum(1 for g in groups if g["pct"] is None)}


def saved_json(data: dict) -> dict:
    """The saved sheet for the page: figures shown to 2 decimals (the rounding is done here, once)."""
    from django.utils import timezone
    shown = lambda t: {k: text(v) for k, v in t.items()}                                           # noqa: E731
    return {"groups": [{"group": g["group"], "from": g["start"].isoformat(), "to": g["end"].isoformat(), "pct": None if g["pct"] is None else format(g["pct"], "f"),
                        "saved": timezone.localtime(g["saved"]).strftime("%Y-%m-%d %H:%M"),
                        "rows": [{"login": r["login"], "demo": r["demo"], "show": {k: text(r[k]) for k in NUMBERS}} for r in g["rows"]],
                        "totals_show": shown(g["totals"])} for g in data["groups"]],
            "totals_show": shown(data["totals"]), "missing_pct": data["missing_pct"]}


def _newest(group: str) -> SheetSnapshot | None:
    snaps = list(SheetSnapshot.objects.filter(group_name=group).order_by("-created_at", "-pk"))
    for old in snaps[1:]:
        old.delete()                                                                                # an older copy of the same group is not kept
    return snaps[0] if snaps else None


def remove_group(group: str) -> int:
    """Takes a whole group out of the saved sheet. Returns how many accounts it held."""
    snap = _newest(group)
    if snap is None:
        return 0
    n = len(snap.rows)
    SheetSnapshot.objects.filter(group_name=group).delete()
    return n


def remove_account(group: str, login) -> bool:
    """Takes one account out of a saved group (the group goes too when it was the last). True when the account was there."""
    snap = _newest(group)
    if snap is None:
        return False
    keep = [r for r in snap.rows if str(r["login"]) != str(login)]
    if len(keep) == len(snap.rows):
        return False
    if not keep:
        snap.delete()
        return True
    snap.rows = keep
    snap.totals = as_json({"error": "", "group": group, "start": snap.start, "end": snap.end, "pct": snap.our_pct, "pct_source": "split", "split": None,
                           "rows": _section(snap)["rows"], "totals": _section(snap)["totals"]})["totals"]
    snap.save(update_fields=["rows", "totals"])
    return True


def set_pct(group: str, pct_text) -> tuple[bool, str]:
    """Changes the sharing % of a saved group (empty means no sharing). The figures follow from the saved profit and loss and deposits; MT5 is not read."""
    snap = _newest(group)
    if snap is None:
        return False, "That group is not on the saved sheet."
    text_ = str(pct_text if pct_text is not None else "").strip()
    pct = parse_pct(text_)
    if text_ and pct is None:
        return False, "Our sharing % must be a number from 0 to 100."
    snap.our_pct = None if pct is None else pct.quantize(Decimal("0.01"))
    sec = _section(snap)
    snap.totals = as_json({"error": "", "group": group, "start": snap.start, "end": snap.end, "pct": snap.our_pct, "pct_source": "typed", "split": None,
                           "rows": sec["rows"], "totals": sec["totals"]})["totals"]
    snap.save(update_fields=["our_pct", "totals"])
    return True, ""


def saved_workbook_rows(data: dict) -> list[list]:
    """The whole saved sheet as the rows of one Excel sheet: for each group a line with its name, its sharing % (the cell its formulas read) and dates, its
    accounts, and its total line; at the end the total of all groups. The sharing columns and every total are formulas."""
    out = [["Saved sheet (all groups)"], [], [label for _, label in COLUMNS]]
    subtotals, pct_cells = [], []
    for g in data["groups"]:
        head = len(out) + 1
        out.append([g["group"], "Our sharing %", g["pct"], f"{g['start'].isoformat()} to {g['end'].isoformat()}"])
        pct_cells.append(f"$C${head}")
        first = head + 1
        for i, r in enumerate(g["rows"]):
            n = first + i
            out.append([r["login"], r["group"], r["pl"], r["deposit"], {"f": f'IF($C${head}="","",C{n}*$C${head}/100)'}, {"f": f'IF($C${head}="","",D{n}*$C${head}/100)'},
                        {"f": f'IF($C${head}="","",C{n}-E{n})'}, {"f": f'IF($C${head}="","",D{n}-F{n})'}])
        last = first + len(g["rows"]) - 1
        sub = last + 1
        line = [f"Total {g['group']}", None]
        for col in "CDEFGH":
            line.append({"f": f"SUM({col}{first}:{col}{last})"} if col in "CD" else {"f": f'IF($C${head}="","",SUM({col}{first}:{col}{last}))'})
        out.append(line)
        subtotals.append(sub)
    grand = ["Total of all groups", None]
    blank = ",".join(f'{c}=""' for c in pct_cells)
    for col in "CDEFGH":
        cells = ",".join(f"{col}{n}" for n in subtotals)
        grand.append({"f": f"SUM({cells})"} if col in "CD" else {"f": f'IF(OR({blank}),"",SUM({cells}))'})
    if subtotals:
        out.append(grand)
    return out


def write_saved_workbook(data: dict, path: str) -> None:
    from . import xlsxmini
    rows = saved_workbook_rows(data)
    bold = {1, 3} | {i for i, r in enumerate(rows, 1) if r and isinstance(r[0], str) and (r[0].startswith("Total") or (len(r) > 1 and r[1] == "Our sharing %"))}
    xlsxmini.write_sheet(path, rows, widths=[12, 38, 18, 14, 22, 26, 28, 34], bold_rows=tuple(sorted(bold)), money_columns=(3, 4, 5, 6, 7, 8))


def workbook_rows(sheet: dict) -> list[list]:
    """The sheet as the rows of an Excel file. The four sharing columns and the totals are real formulas (the same in every row, pointing at their own row
    and at the % cell B3), so the file can be checked and changed in Excel. With no % in B3 the sharing columns stay empty."""
    first = 6
    last = first + len(sheet["rows"]) - 1
    out = [["Group sheet", sheet["group"]],
           ["Period", f"{sheet['start'].isoformat()} to {sheet['end'].isoformat()}"],
           ["Our sharing %", sheet["pct"]],
           [],
           [label for _, label in COLUMNS]]
    for i, r in enumerate(sheet["rows"]):
        n = first + i
        out.append([r["login"], r["group"], r["pl"], r["deposit"],
                    {"f": f'IF($B$3="","",C{n}*$B$3/100)'}, {"f": f'IF($B$3="","",D{n}*$B$3/100)'},
                    {"f": f'IF($B$3="","",C{n}-E{n})'}, {"f": f'IF($B$3="","",D{n}-F{n})'}])
    total = ["Total", None]
    for col in "CDEFGH":
        total.append({"f": f'SUM({col}{first}:{col}{last})'} if col in "CD" else {"f": f'IF($B$3="","",SUM({col}{first}:{col}{last}))'})
    out.append(total)
    return out


def write_workbook(sheet: dict, path: str) -> None:
    from . import xlsxmini
    rows = workbook_rows(sheet)
    xlsxmini.write_sheet(path, rows, widths=[12, 38, 18, 14, 22, 26, 28, 34], bold_rows=(1, 5, len(rows)), money_columns=(3, 4, 5, 6, 7, 8))
