"""The Settlement page's Group sheet: the manual Excel sheet (Trade ID, Group, P&L, Deposit, company sharing, client / partner sharing) made from MT5.

Read only. Nothing here settles, sends to MT5 or moves money; saving a sheet only stores a copy of what is on the screen.

One formula per column, the same for every row (P = profit and loss of the period, D = NET deposit of the period = money deposited less money withdrawn, as in the manager's Deposit and
Withdrawal report and the manual VR 19 sheet, S = our sharing %):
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

COLUMNS = (("login", "Trade ID"), ("group", "Group"), ("pl", "Profit and loss"), ("deposit", "Deposit (net)"),
           ("co_pl", "Company sharing P&L"), ("co_dep", "Company sharing in deposit"),
           ("cl_pl", "Client / partner sharing P&L"), ("cl_dep", "Client / partner sharing in deposit"))
NUMBERS = ("pl", "deposit", "co_pl", "co_dep", "cl_pl", "cl_dep")
EXTRAS = ("withdraw", "now", "ib")                              # shown beside the sharing columns, never shared: money taken out in the dates, the balance now, the IB commission
EXTRA_LABELS = (("withdraw", "Withdraw"), ("now", "Balance now"), ("ib", "IB commission"))
AFTER = ("co_net",)                                             # worked out from the others: company sharing P&L less the IB commission (the IB is our cost)
AFTER_LABELS = (("co_net", "Company result after IB"),)
ALL_COLUMNS = COLUMNS + EXTRA_LABELS + AFTER_LABELS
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
    for k in NUMBERS + EXTRAS + AFTER:
        values = [r.get(k) for r in rows]
        out[k] = None if any(v is None for v in values) else sum(values, Decimal(0))
    out["gross"] = None if out["deposit"] is None or out["withdraw"] is None else out["deposit"] + out["withdraw"]          # deposited before the withdrawals came off
    return out


def ib_by_login(start: date, end: date) -> dict:
    """{login: IB commission in USD that the IB module recorded for that account's trading in the dates}: every recorded commission (per lot, spread share, sub-IB
    difference), with reversals taken off because they are stored as negative amounts. Deposit-share and CPA commissions are not tied to one account and are
    not in it. The IB is paid by us, so this is our cost. Read only."""
    from datetime import datetime, time, timezone as dt_tz
    from django.db.models import Sum
    from ib.models import IBCommission
    first = datetime.combine(start, time.min, tzinfo=dt_tz.utc)
    last = datetime.combine(end, time.max, tzinfo=dt_tz.utc)
    rows = (IBCommission.objects.filter(earned_at__gte=first, earned_at__lte=last, source_account__isnull=False)
            .values("source_account__login").annotate(total=Sum("amount")))
    return {r["source_account__login"]: r["total"] or Decimal(0) for r in rows}


def after_ib(row: dict) -> Decimal | None:
    """Company sharing P&L less the IB commission (None when there is no sharing, or the saved copy has no IB figure)."""
    if row.get("co_pl") is None or row.get("ib") is None:
        return None
    return row["co_pl"] - row["ib"]


def build(group: str, start: date, end: date, pct_text=None, figures: dict | None = None) -> dict:
    """The sheet for a group and dates. {"error": sentence} when something cannot be read. pct_text is the % the desk typed; empty means the group's own
    split (ours = 100 - client / partner %), and when there is none either, no sharing."""
    got = group_settlement.group_accounts(group, limit=None)
    if got["error"]:
        return {"error": got["error"]}
    if figures is None:                                                           # several groups at once read MT5 once and hand the figures in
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
    ib = ib_by_login(start, end)
    for a in got["accounts"]:
        mine = figures.get(a["login"], {"pl": 0.0, "deposit": 0.0, "withdraw": 0.0})
        withdraw = to_decimal(repr(mine.get("withdraw", 0.0)))
        row = row_figures(repr(mine["pl"]), to_decimal(repr(mine["deposit"])) - withdraw, pct)             # net: what was taken out is already off the deposit
        row.update(login=a["login"], group=a["group"], demo=a["demo"], gross=to_decimal(repr(mine["deposit"])), withdraw=to_decimal(repr(mine.get("withdraw", 0.0))), now=to_decimal(repr(a["balance"])), ib=ib.get(a["login"], Decimal(0)), trades=int(mine.get("trades", 0)))
        row["co_net"] = after_ib(row)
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
            "rows": [{"login": r["login"], "group": r["group"], "demo": r["demo"], **{k: exact(r.get(k)) for k in NUMBERS + EXTRAS + AFTER + ("gross",)}, "show": {k: text(r.get(k)) for k in NUMBERS + EXTRAS + AFTER}}
                     for r in sheet["rows"]],
            "totals": {k: exact(v) for k, v in sheet["totals"].items()}, "totals_show": {k: text(v) for k, v in sheet["totals"].items()}}


def _own_a(group: str) -> Decimal | None:
    """The A-book % of the group's own split (typed on All MT5 accounts), or None."""
    own = (group_settlement.group_sharing(group)["split"] or {}).get("a")
    return None if own is None else Decimal(own)


def saved_a_pct(snap: SheetSnapshot) -> Decimal | None:
    """The A-book % of a saved group: the one kept with the save (typed on the saved sheet; the key is there but empty when it was removed), else the A-book %
    of the group's own split. It is kept inside the saved totals, so no new column is needed."""
    if "a_pct" in (snap.totals or {}):
        v = snap.totals["a_pct"]
        return None if v in (None, "") else Decimal(str(v))
    return _own_a(snap.group_name)


def saved_a_add(snap: SheetSnapshot) -> Decimal | None:
    """The amount the desk added by hand to this group's A-book figure (plus or minus), kept with the save like the A-book %; None when there is none."""
    v = (snap.totals or {}).get("a_add")
    return None if v in (None, "") else Decimal(str(v))


def parse_amount(text_) -> Decimal | None:
    """A typed amount, plus or minus, commas allowed; None when empty or not a sensible number."""
    t = str(text_ if text_ is not None else "").strip().replace(",", "")
    if not t:
        return None
    try:
        n = Decimal(t)
    except InvalidOperation:
        return None
    return n if n.is_finite() and abs(n) <= Decimal("1000000000") else None


def _with_a(totals: dict, a_pct: Decimal | None, a_add: Decimal | None = None) -> dict:
    out = {**totals, "a_pct": None if a_pct is None else format(a_pct, "f")}
    out.pop("a_add", None)
    if a_add is not None:
        out["a_add"] = format(a_add, "f")
    return out


def save_snapshot(sheet: dict, user) -> SheetSnapshot:
    """Keeps this group in THE one saved sheet: the group's section is replaced by the sheet as it is now (a second save of the same group does not add a
    second copy). Only writes the saved-sheet row of this group; nothing else is touched."""
    data = as_json(sheet)
    with transaction.atomic():
        before = SheetSnapshot.objects.filter(group_name=sheet["group"]).order_by("-created_at", "-pk").first()
        a_pct = saved_a_pct(before) if before is not None else _own_a(sheet["group"])               # saving again keeps the A-book % that was typed on the saved sheet
        a_add = saved_a_add(before) if before is not None else None                                 # ... and the amount added by hand
        SheetSnapshot.objects.filter(group_name=sheet["group"]).delete()
        return SheetSnapshot.objects.create(group_name=sheet["group"], start=sheet["start"], end=sheet["end"], actor=user,
                                            our_pct=None if sheet["pct"] is None else sheet["pct"].quantize(Decimal("0.01")), rows=data["rows"], totals=_with_a(data["totals"], a_pct, a_add))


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
    a_pct = saved_a_pct(snap)
    a_add = saved_a_add(snap)
    rows = []
    for r in snap.rows:
        extras = {k: (to_decimal(r[k]) if r.get(k) is not None else None) for k in EXTRAS}            # an older save has none: shown as "-"
        deposit = r["deposit"]
        if r.get("gross") is None and r.get("withdraw") is not None:                                   # saved while Deposit was still the gross figure: take the withdrawals off
            deposit = to_decimal(r["deposit"]) - to_decimal(r["withdraw"])
        row = {"login": r["login"], "group": snap.group_name, "demo": bool(r.get("demo")), **row_figures(r["pl"], deposit, pct), **extras}
        row["co_net"] = after_ib(row)                                                                  # follows the % when it is changed; empty for a save without an IB figure
        row["a_pay"] = None if a_pct is None else -row["pl"] * a_pct / HUNDRED                         # we pay the liquidity provider when the clients lost
        rows.append(row)
    rows.sort(key=lambda r: r["login"])
    totals = totals_of(rows)
    totals["a_pay"] = None if a_pct is None and a_add is None else (Decimal(0) if a_pct is None else sum((r["a_pay"] for r in rows), Decimal(0))) + (a_add or Decimal(0))
    return {"group": snap.group_name, "start": snap.start, "end": snap.end, "pct": pct, "a_pct": a_pct, "a_add": a_add, "saved": snap.created_at, "rows": rows, "totals": totals}


def saved_sheet() -> dict:
    """{"groups": [...], "totals": the sums over every row of every group; a sharing total is empty while a group has no sharing %}."""
    groups = [_section(s) for s in saved_groups()]
    every = [r for g in groups for r in g["rows"]]
    totals = totals_of(every)
    shown_a = [g["totals"]["a_pay"] for g in groups if g["totals"]["a_pay"] is not None]                # a group with no A-book % and no amount is left out of that total
    totals["a_pay"] = sum(shown_a, Decimal(0)) if shown_a else None
    return {"groups": groups, "totals": totals, "missing_pct": sum(1 for g in groups if g["pct"] is None),
            "missing_a": sum(1 for g in groups if g["a_pct"] is None and g["a_add"] is None)}


def saved_json(data: dict) -> dict:
    """The saved sheet for the page: figures shown to 2 decimals (the rounding is done here, once)."""
    from django.utils import timezone
    shown = lambda t: {k: text(v) for k, v in t.items()}                                           # noqa: E731
    return {"groups": [{"group": g["group"], "from": g["start"].isoformat(), "to": g["end"].isoformat(), "pct": None if g["pct"] is None else format(g["pct"], "f"),
                        "a_pct": None if g["a_pct"] is None else format(g["a_pct"], "f"), "a_add": None if g["a_add"] is None else format(g["a_add"], "f"), "a_add_show": text(g["a_add"]), "saved": timezone.localtime(g["saved"]).strftime("%Y-%m-%d %H:%M"),
                        "rows": [{"login": r["login"], "demo": r["demo"], "show": {**{k: text(r[k]) for k in NUMBERS + EXTRAS + AFTER}, "a_pay": text(r["a_pay"])}} for r in g["rows"]],
                        "totals_show": shown(g["totals"])} for g in data["groups"]],
            "totals_show": shown(data["totals"]), "missing_pct": data["missing_pct"], "missing_a": data["missing_a"]}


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
    a_pct, a_add = saved_a_pct(snap), saved_a_add(snap)
    snap.rows = keep
    snap.totals = _with_a(snap.totals, a_pct, a_add)                                                # the A-book % and amount stay with the save while its figures are worked out again
    sec = _section(snap)
    snap.totals = _with_a(as_json({"error": "", "group": group, "start": snap.start, "end": snap.end, "pct": snap.our_pct, "pct_source": "split", "split": None,
                                   "rows": sec["rows"], "totals": sec["totals"]})["totals"], a_pct, a_add)
    snap.save(update_fields=["rows", "totals"])
    return True


def set_pct(group: str, pct_text, a_text=None, add_text=None) -> tuple[bool, str]:
    """Changes the sharing % of a saved group (empty means no sharing) and, when a_text is given, its A-book % (empty removes it) and, when add_text is given, the
    amount added by hand to its A-book figure (plus or minus; empty removes it). The figures follow from the saved profit and loss and deposits; MT5 is not read."""
    snap = _newest(group)
    if snap is None:
        return False, "That group is not on the saved sheet."
    text_ = str(pct_text if pct_text is not None else "").strip()
    pct = parse_pct(text_)
    if text_ and pct is None:
        return False, "Our sharing % must be a number from 0 to 100."
    a_pct = saved_a_pct(snap)
    if a_text is not None:
        a_clean = str(a_text).strip()
        a_new = parse_pct(a_clean)
        if a_clean and a_new is None:
            return False, "The A-book % must be a number from 0 to 100."
        a_pct = None if a_new is None else a_new.quantize(Decimal("0.01"))
    a_add = saved_a_add(snap)
    if add_text is not None:
        add_clean = str(add_text).strip()
        add_new = parse_amount(add_clean)
        if add_clean and add_new is None:
            return False, "The A-book amount must be a number (plus or minus)."
        a_add = None if add_new is None else add_new.quantize(Decimal("0.01"))
    snap.our_pct = None if pct is None else pct.quantize(Decimal("0.01"))
    snap.totals = _with_a(snap.totals, a_pct, a_add)
    sec = _section(snap)
    snap.totals = _with_a(as_json({"error": "", "group": group, "start": snap.start, "end": snap.end, "pct": snap.our_pct, "pct_source": "typed", "split": None,
                                   "rows": sec["rows"], "totals": sec["totals"]})["totals"], a_pct, a_add)
    snap.save(update_fields=["our_pct", "totals"])
    return True, ""


def saved_workbook_rows(data: dict) -> list[list]:
    """The whole saved sheet as the rows of one Excel sheet: for each group a line with its name, its sharing % (the cell its formulas read) and dates, its
    accounts, and its total line; at the end the total of all groups. The sharing columns and every total are formulas."""
    out = [["Saved sheet (all groups)"], [], [label for _, label in ALL_COLUMNS] + ["To pay A-book (LP)"]]
    subtotals, pct_cells = [], []
    for g in data["groups"]:
        head = len(out) + 1
        out.append([g["group"], "Our sharing %", g["pct"], f"{g['start'].isoformat()} to {g['end'].isoformat()}", "A-book %", g["a_pct"], "A-book amount added", g["a_add"]])
        pct_cells.append(f"$C${head}")
        first = head + 1
        for i, r in enumerate(g["rows"]):
            n = first + i
            out.append([r["login"], r["group"], r["pl"], r["deposit"], {"f": f'IF($C${head}="","",C{n}*$C${head}/100)'}, {"f": f'IF($C${head}="","",D{n}*$C${head}/100)'},
                        {"f": f'IF($C${head}="","",C{n}-E{n})'}, {"f": f'IF($C${head}="","",D{n}-F{n})'}, r.get("withdraw"), r.get("now"), r.get("ib"),
                        {"f": f'IF(OR($C${head}="",K{n}=""),"",E{n}-K{n})'}, {"f": f'IF($F${head}="","",-C{n}*$F${head}/100)'}])
        last = first + len(g["rows"]) - 1
        sub = last + 1
        line = [f"Total {g['group']}", None]
        for col in "CDEFGH":
            line.append({"f": f"SUM({col}{first}:{col}{last})"} if col in "CD" else {"f": f'IF($C${head}="","",SUM({col}{first}:{col}{last}))'})
        line += [{"f": f"SUM({col}{first}:{col}{last})"} for col in "IJK"]
        line.append({"f": f'IF(OR($C${head}="",COUNT(K{first}:K{last})<{len(g["rows"])}),"",SUM(L{first}:L{last}))'})
        line.append({"f": f'IF(AND($F${head}="",$H${head}=""),"",SUM(M{first}:M{last})+N($H${head}))'})                  # the % figures plus the amount added by hand
        out.append(line)
        subtotals.append(sub)
    grand = ["Total of all groups", None]
    blank = ",".join(f'{c}=""' for c in pct_cells)
    for col in "CDEFGH":
        cells = ",".join(f"{col}{n}" for n in subtotals)
        grand.append({"f": f"SUM({cells})"} if col in "CD" else {"f": f'IF(OR({blank}),"",SUM({cells}))'})
    grand += [{"f": f"SUM({','.join(f'{col}{n}' for n in subtotals)})"} for col in "IJK"]
    grand.append({"f": f'IF(OR({blank}),"",SUM({",".join(f"L{n}" for n in subtotals)}))'})
    grand.append({"f": f"SUM({','.join(f'M{n}' for n in subtotals)})"})                                   # only the groups that have an A-book % are in it
    if subtotals:
        out.append(grand)
    return out


def write_saved_workbook(data: dict, path: str) -> None:
    from . import xlsxmini
    rows = saved_workbook_rows(data)
    bold = {1, 3} | {i for i, r in enumerate(rows, 1) if r and isinstance(r[0], str) and (r[0].startswith("Total") or (len(r) > 1 and r[1] == "Our sharing %"))}
    xlsxmini.write_sheet(path, rows, widths=[12, 38, 18, 14, 22, 26, 28, 34, 14, 16, 16, 24, 20], bold_rows=tuple(sorted(bold)), money_columns=(3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13))


def workbook_rows(sheet: dict) -> list[list]:
    """The sheet as the rows of an Excel file. The four sharing columns and the totals are real formulas (the same in every row, pointing at their own row
    and at the % cell B3), so the file can be checked and changed in Excel. With no % in B3 the sharing columns stay empty."""
    first = 6
    last = first + len(sheet["rows"]) - 1
    out = [["Group sheet", sheet["group"]],
           ["Period", f"{sheet['start'].isoformat()} to {sheet['end'].isoformat()}"],
           ["Our sharing %", sheet["pct"]],
           [],
           [label for _, label in ALL_COLUMNS]]
    for i, r in enumerate(sheet["rows"]):
        n = first + i
        out.append([r["login"], r["group"], r["pl"], r["deposit"],
                    {"f": f'IF($B$3="","",C{n}*$B$3/100)'}, {"f": f'IF($B$3="","",D{n}*$B$3/100)'},
                    {"f": f'IF($B$3="","",C{n}-E{n})'}, {"f": f'IF($B$3="","",D{n}-F{n})'}, r.get("withdraw"), r.get("now"), r.get("ib"),
                    {"f": f'IF(OR($B$3="",K{n}=""),"",E{n}-K{n})'}])
    total = ["Total", None]
    for col in "CDEFGH":
        total.append({"f": f'SUM({col}{first}:{col}{last})'} if col in "CD" else {"f": f'IF($B$3="","",SUM({col}{first}:{col}{last}))'})
    total += [{"f": f"SUM({col}{first}:{col}{last})"} for col in "IJK"]
    total.append({"f": f'IF($B$3="","",SUM(L{first}:L{last}))'})
    out.append(total)
    return out


def write_workbook(sheet: dict, path: str) -> None:
    from . import xlsxmini
    rows = workbook_rows(sheet)
    xlsxmini.write_sheet(path, rows, widths=[12, 38, 18, 14, 22, 26, 28, 34, 14, 16, 16, 24], bold_rows=(1, 5, len(rows)), money_columns=(3, 4, 5, 6, 7, 8, 9, 10, 11, 12))


# ---------------------------------------------------------------- the overview of all groups

OVERVIEW_NUMBERS = ("pl", "deposit", "withdraw", "balance", "co_pl", "co_bal", "ib", "co_net")


def overview(start: date, end: date) -> dict:
    """One line for every live group that has accounts: how many accounts, the profit and loss and the deposits of the dates, the balance at the end of the
    last day, and (when the group has a split) our sharing % with the company sharing of the P&L and of the balance. Read only, the same figures as each
    group's own sheet (a group's line is the total of its sheet). The grand total of the sharing columns counts only the groups that have a %, and says how
    many have none."""
    from .models import BookGroupSplit
    from .views_staff import _mt5_users_rows
    figures, error = group_settlement.period_figures(start, end)
    if error:
        return {"error": f"Profit and loss and deposits could not be read: {error}"}
    ib_cost = ib_by_login(start, end)
    by_group: dict[str, list] = {}
    for r in _mt5_users_rows()["rows"]:
        by_group.setdefault(r["group"].lower(), []).append(r["login"])
    splits = {x.group_name.lower(): x for x in BookGroupSplit.objects.all()}
    groups = []
    for g in group_settlement.group_choices():
        logins = by_group.get(g["name"].lower(), [])
        if not logins:
            continue
        mine = [figures.get(login, {"pl": 0.0, "deposit": 0.0, "withdraw": 0.0, "close": None}) for login in logins]
        pl = sum((Decimal(repr(m["pl"])) for m in mine), Decimal(0))
        withdraw = sum((Decimal(repr(m.get("withdraw", 0.0))) for m in mine), Decimal(0))
        deposit = sum((Decimal(repr(m["deposit"])) for m in mine), Decimal(0)) - withdraw                  # net, the same as the group's own sheet
        balance = sum((Decimal(repr(m["close"])) for m in mine if m["close"] is not None), Decimal(0))
        ib = sum((ib_cost.get(login, Decimal(0)) for login in logins), Decimal(0))
        split = splits.get(g["name"].lower())
        pct = None if split is None else HUNDRED - split.c_pct
        groups.append({"group": g["name"], "book": g["book"], "accounts": len(logins), "pl": pl, "deposit": deposit, "withdraw": withdraw, "balance": balance, "pct": pct,
                       "co_pl": None if pct is None else pl * pct / HUNDRED, "co_bal": None if pct is None else balance * pct / HUNDRED, "ib": ib,
                       "co_net": None if pct is None else pl * pct / HUNDRED - ib})
    groups.sort(key=lambda x: x["group"].lower())
    total = {k: sum((x[k] for x in groups), Decimal(0)) for k in ("pl", "deposit", "withdraw", "balance")}
    shared = [x for x in groups if x["pct"] is not None]
    total["co_pl"] = sum((x["co_pl"] for x in shared), Decimal(0))
    total["co_bal"] = sum((x["co_bal"] for x in shared), Decimal(0))
    total["ib"] = sum((x["ib"] for x in groups), Decimal(0))
    total["co_net"] = sum((x["co_net"] for x in shared), Decimal(0))
    total["accounts"] = sum(x["accounts"] for x in groups)
    return {"error": "", "start": start, "end": end, "groups": groups, "totals": total, "with_pct": len(shared), "without_pct": len(groups) - len(shared)}


def overview_json(data: dict) -> dict:
    if data.get("error"):
        return {"error": data["error"]}
    return {"error": "", "from": data["start"].isoformat(), "to": data["end"].isoformat(), "with_pct": data["with_pct"], "without_pct": data["without_pct"],
            "groups": [{"group": g["group"], "book": g["book"], "accounts": g["accounts"], "pct": None if g["pct"] is None else format(g["pct"], "f"),
                        "show": {k: text(g[k]) for k in OVERVIEW_NUMBERS}} for g in data["groups"]],
            "totals_show": {**{k: text(data["totals"][k]) for k in OVERVIEW_NUMBERS}, "accounts": str(data["totals"]["accounts"])}}


def overview_workbook_rows(data: dict) -> list[list]:
    out = [["All groups overview", f"{data['start'].isoformat()} to {data['end'].isoformat()}"],
           [f"Sharing totals count only the {data['with_pct']} groups that have a sharing %; {data['without_pct']} groups have none."],
           ["Group", "Book", "Accounts", "Profit and loss", "Deposit (net)", "Balance", "Our sharing %", "Company sharing P&L", "Company sharing in balance", "Withdraw", "IB commission", "Company result after IB"]]
    first = len(out) + 1
    for i, g in enumerate(data["groups"]):
        n = first + i
        out.append([g["group"], g["book"], g["accounts"], g["pl"], g["deposit"], g["balance"], g["pct"],
                    {"f": f'IF(G{n}="","",D{n}*G{n}/100)'}, {"f": f'IF(G{n}="","",F{n}*G{n}/100)'}, g["withdraw"], g["ib"],
                    {"f": f'IF(G{n}="","",H{n}-K{n})'}])
    last = first + len(data["groups"]) - 1
    out.append(["Total of all groups", None] + [{"f": f"SUM({c}{first}:{c}{last})"} for c in "CDEF"] + [None] + [{"f": f"SUM({c}{first}:{c}{last})"} for c in "HIJKL"])
    return out


def write_overview_workbook(data: dict, path: str) -> None:
    from . import xlsxmini
    rows = overview_workbook_rows(data)
    xlsxmini.write_sheet(path, rows, widths=[58, 12, 10, 18, 14, 16, 14, 22, 26, 14, 16, 24], bold_rows=(1, 3, len(rows)), money_columns=(4, 5, 6, 7, 8, 9, 10, 11, 12))


# ---------------------------------------------------------------- several groups side by side

MOST_GROUPS = 40
SEL_KEYS = ("pl", "now", "gross", "wd", "deposit", "co_pl", "co_dep", "cl_pl", "cl_dep", "ib", "co_net")


def selection(groups, start: date, end: date, pct_text=None, a_text=None) -> dict:
    """The groups the desk picked, side by side for the dates: for each group its accounts, how many of them traded in the dates (closed at least one position),
    profit and loss, balance now, deposits, withdrawals, net deposit and our sharing, and the total. Every figure is the one the group's own sheet shows (the same
    build()), MT5 is read once for all of them. pct_text is typed once for all groups; empty means each group's own split. a_text is the A-book % the same
    way (empty = the A-book % of the group's own split). A-book to pay = minus the clients' result times the A-book %: when the clients lose we pay the liquidity
    provider, when they win it pays us (a minus figure). Read only."""
    names = []
    for g in groups or []:
        g = (g or "").strip()
        if g and g.lower() not in (n.lower() for n in names):
            names.append(g)
    if not names:
        return {"error": "Pick at least one group."}
    if len(names) > MOST_GROUPS:
        return {"error": f"Pick at most {MOST_GROUPS} groups at a time."}
    figures, error = group_settlement.period_figures(start, end)
    if error:
        return {"error": f"Profit and loss and deposits could not be read: {error}"}
    lines = []
    typed_a = parse_pct(a_text)
    for name in names:
        sheet = build(name, start, end, pct_text, figures=figures)
        if sheet.get("error"):
            return {"error": f"{name}: {sheet['error']}"}
        own = (group_settlement.group_sharing(name)["split"] or {}).get("a")
        a_pct = typed_a if typed_a is not None else (None if own is None else Decimal(own))
        for r in sheet["rows"]:
            r["a_pay"] = None if a_pct is None else -r["pl"] * a_pct / HUNDRED
        sheet["totals"]["a_pay"] = None if a_pct is None else sum((r["a_pay"] for r in sheet["rows"]), Decimal(0))
        lines.append({"group": sheet["group"], "pct": sheet["pct"], "pct_source": sheet["pct_source"], "a_pct": a_pct, "accounts": len(sheet["rows"]),
                      "traded": sum(1 for r in sheet["rows"] if r["trades"]), "rows": sheet["rows"], "totals": sheet["totals"]})
    every = [r for line in lines for r in line["rows"]]
    totals = totals_of(every)
    shared = [r for r in every if r["co_pl"] is not None]                             # a group with no sharing % is left out of the sharing totals
    for k, v in totals_of(shared).items():
        if k in ("co_pl", "co_dep", "cl_pl", "cl_dep", "co_net"):
            totals[k] = v
    with_a = [r for r in every if r["a_pay"] is not None]                              # a group with no A-book % is left out of that total
    totals["a_pay"] = sum((r["a_pay"] for r in with_a), Decimal(0)) if with_a else None
    return {"error": "", "start": start, "end": end, "groups": lines, "totals": totals, "accounts": len(every), "traded": sum(line["traded"] for line in lines),
            "without_pct": sum(1 for line in lines if line["pct"] is None), "without_a": sum(1 for line in lines if line["a_pct"] is None), "typed_pct": parse_pct(pct_text),
            "typed_a": typed_a}


def _shown(t: dict) -> dict:
    """The figures of one total or one account for the screen. Withdrawals are shown as a minus, the way MT5 books them."""
    return {"pl": text(t.get("pl")), "now": text(t.get("now")), "gross": text(t.get("gross")), "wd": text(None if t.get("withdraw") is None else -t["withdraw"]),
            "deposit": text(t.get("deposit")), "co_pl": text(t.get("co_pl")), "co_dep": text(t.get("co_dep")), "cl_pl": text(t.get("cl_pl")), "cl_dep": text(t.get("cl_dep")),
            "ib": text(t.get("ib")), "co_net": text(t.get("co_net")), "a_pay": text(t.get("a_pay"))}


def selection_json(data: dict) -> dict:
    if data.get("error"):
        return {"error": data["error"]}
    return {"error": "", "from": data["start"].isoformat(), "to": data["end"].isoformat(), "accounts": data["accounts"], "traded": data["traded"],
            "without_pct": data["without_pct"], "without_a": data["without_a"], "typed_pct": None if data["typed_pct"] is None else format(data["typed_pct"].normalize(), "f"),
            "typed_a": None if data["typed_a"] is None else format(data["typed_a"].normalize(), "f"),
            "groups": [{"group": g["group"], "pct": None if g["pct"] is None else format(g["pct"].normalize(), "f"), "a_pct": None if g["a_pct"] is None else format(g["a_pct"].normalize(), "f"),
                        "accounts": g["accounts"], "traded": g["traded"],
                        "show": _shown(g["totals"]),
                        "rows": [{"login": r["login"], "demo": r["demo"], "traded": bool(r["trades"]), "show": _shown(r)} for r in g["rows"]]} for g in data["groups"]],
            "totals_show": _shown(data["totals"])}


def selection_workbook_rows(data: dict) -> list[list]:
    """The groups on top (one line each, added up from the accounts below with real formulas), the accounts of every group below them. Net deposit = Deposits +
    Withdrawals (withdrawals are negative); the sharing columns, the result after IB and the A-book amount are formulas on the % cells of the group's line."""
    n_groups = len(data["groups"])
    g_first = 5
    g_last = g_first + n_groups - 1
    total_row = g_last + 1
    acc_first_header = total_row + 3
    out = [["Selected groups", f"{data['start'].isoformat()} to {data['end'].isoformat()}"],
           [f"{n_groups} groups, {data['accounts']} accounts, {data['traded']} of them traded in these dates. Withdrawals are negative. Sharing columns are empty for a group with no sharing %."],
           [],
           ["Group", "Accounts", "Traded", "Realized P&L", "Balance now", "Deposits", "Withdrawals", "Net deposit", "Our sharing %", "Company sharing P&L", "Company sharing in deposit", "IB commission", "Company result after IB", "A-book %", "To pay A-book (LP)"]]
    blocks, row_no = [], acc_first_header + 1
    for g in data["groups"]:
        blocks.append((row_no, row_no + len(g["rows"]) - 1))
        row_no += len(g["rows"])
    for i, g in enumerate(data["groups"]):
        n = g_first + i
        a, b = blocks[i]
        if not g["rows"]:                                                           # a group with no accounts: a line of zeros (a reversed range would add the wrong rows)
            out.append([g["group"], 0, 0, 0, 0, 0, 0, {"f": f"F{n}+G{n}"}, g["pct"], {"f": f'IF(I{n}="","",D{n}*I{n}/100)'}, {"f": f'IF(I{n}="","",H{n}*I{n}/100)'}, 0, {"f": f'IF(I{n}="","",J{n}-L{n})'}, g["a_pct"], {"f": f'IF(N{n}="","",-D{n}*N{n}/100)'}])
            continue
        out.append([g["group"], {"f": f"COUNT(B{a}:B{b})"}, {"f": f'COUNTIF(C{a}:C{b},"Yes")'}] + [{"f": f"SUM({c}{a}:{c}{b})"} for c in "DEFG"] + [{"f": f"F{n}+G{n}"}, g["pct"],
                    {"f": f'IF(I{n}="","",D{n}*I{n}/100)'}, {"f": f'IF(I{n}="","",H{n}*I{n}/100)'}, {"f": f"SUM(L{a}:L{b})"}, {"f": f'IF(I{n}="","",J{n}-L{n})'},
                    g["a_pct"], {"f": f'IF(N{n}="","",-D{n}*N{n}/100)'}])
    out.append(["Total of the groups"] + [{"f": f"SUM({c}{g_first}:{c}{g_last})"} for c in "BCDEFGH"] + [None] + [{"f": f"SUM({c}{g_first}:{c}{g_last})"} for c in "JKLM"] + [None, {"f": f"SUM(O{g_first}:O{g_last})"}])
    out += [[], ["Accounts of each group"], ["Group", "Trade ID", "Traded", "Realized P&L", "Balance now", "Deposits", "Withdrawals", "Net deposit", "Our sharing %", "Company sharing P&L", "Company sharing in deposit", "IB commission", "Company result after IB", "A-book %", "To pay A-book (LP)"]]
    for i, g in enumerate(data["groups"]):
        gl = g_first + i
        for j, r in enumerate(g["rows"]):
            n = blocks[i][0] + j
            out.append([g["group"], r["login"], "Yes" if r["trades"] else "No", r["pl"], r["now"], r["gross"], -r["withdraw"], {"f": f"F{n}+G{n}"}, {"f": f'IF($I${gl}="","",$I${gl})'},
                        {"f": f'IF(I{n}="","",D{n}*I{n}/100)'}, {"f": f'IF(I{n}="","",H{n}*I{n}/100)'}, r["ib"], {"f": f'IF(I{n}="","",J{n}-L{n})'},
                        {"f": f'IF($N${gl}="","",$N${gl})'}, {"f": f'IF(N{n}="","",-D{n}*N{n}/100)'}])
    return out


def write_selection_workbook(data: dict, path: str) -> None:
    from . import xlsxmini
    rows = selection_workbook_rows(data)
    head_rows = {1, 4, len(data["groups"]) + 5, len(data["groups"]) + 7, len(data["groups"]) + 8}
    xlsxmini.write_sheet(path, rows, widths=[58, 12, 10, 16, 16, 14, 14, 14, 14, 20, 24, 16, 24, 12, 20], bold_rows=tuple(sorted(head_rows)), money_columns=(4, 5, 6, 7, 8, 10, 11, 12, 13, 15))
