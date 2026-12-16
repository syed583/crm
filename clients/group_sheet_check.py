"""Checks a manual Excel group sheet (like VR 19) against the CRM's formulas, and against MT5 through the CRM. Read only: it opens the file and reads MT5,
it changes nothing. Logins only, never names.

The workbook layout: row 2 has the headers (Trade Id, Group, Profit n Loss, Deposit, company sharing P&L, company sharing in deposit); the accounts start on
row 3. Columns C and D are the inputs; E and F are what the sheet says, checked against the CRM formulas
    company sharing P&L = P&L x our sharing % / 100, company sharing in deposit = Deposit x our sharing % / 100.
"""

from __future__ import annotations

import re
from decimal import Decimal

from . import group_sheet, xlsxmini

FIRST_ROW = 3


def read_rows(path: str) -> list[dict]:
    """Every account row of the workbook: login, group, the typed P&L and deposit (text such as "00" counts as 0 and is flagged) and what columns E and F hold."""
    cells = xlsxmini.read_cells(path)
    rows, r = [], FIRST_ROW
    while f"A{r}" in cells:
        c = lambda col: cells.get(f"{col}{r}")                                                   # noqa: E731
        item = {"row": r, "login": int(cells[f"A{r}"]["v"]), "group": str(c("B")["v"]).strip() if c("B") else ""}
        for col, key in (("C", "pl"), ("D", "deposit")):
            cell = c(col)
            item[key] = group_sheet.to_decimal(cell["v"] if cell else None)
            item[key + "_text"] = bool(cell and cell["t"] == "s")                                 # a number typed as text
            item[key + "_raw"] = None if not cell else cell["v"]
        for col, key in (("E", "co_pl"), ("F", "co_dep")):
            cell = c(col)
            item[key] = group_sheet.to_decimal(cell["v"] if cell else None)
            item[key + "_formula"] = None if not cell else cell["f"]
            item[key + "_present"] = cell is not None
        rows.append(item)
        r += 1
    return rows


def _own_row(formula: str | None, row: int, column: str) -> bool:
    """True when the formula reads only its own row (for example C7*0.5 or D7/2 on row 7)."""
    if not formula:
        return False
    refs = re.findall(r"\$?([A-Z]{1,2})\$?(\d+)", formula)
    return bool(refs) and all(int(n) == row for _, n in refs)


def analyse(rows: list[dict], pct: Decimal) -> dict:
    """What the workbook says against what the CRM formulas give for the same P&L and deposit."""
    right = [group_sheet.row_figures(x["pl"], x["deposit"], pct) for x in rows]
    sheet_tot = {"pl": sum((x["pl"] for x in rows), Decimal(0)), "deposit": sum((x["deposit"] for x in rows), Decimal(0)),
                 "co_pl": sum((x["co_pl"] for x in rows), Decimal(0)), "co_dep": sum((x["co_dep"] for x in rows), Decimal(0))}
    crm_tot = group_sheet.totals_of(right)
    out = {"rows": len(rows), "sheet_totals": sheet_tot, "crm_totals": {k: crm_tot[k] for k in ("pl", "deposit", "co_pl", "co_dep")}, "wrong": [], "text": [], "hardcoded": [], "other_row": []}
    for x, ok in zip(rows, right):
        for key, label in (("co_pl", "company sharing P&L"), ("co_dep", "company sharing in deposit")):
            if x[key] != ok[key]:
                out["wrong"].append({"row": x["row"], "login": x["login"], "column": label, "sheet": x[key], "crm": ok[key], "difference": ok[key] - x[key], "formula": x[key + "_formula"]})
            if x[key + "_present"] and x[key + "_formula"] is None:
                out["hardcoded"].append({"row": x["row"], "login": x["login"], "column": label, "value": x[key], "crm": ok[key]})
            elif x[key + "_formula"] and not _own_row(x[key + "_formula"], x["row"], "E"):
                out["other_row"].append({"row": x["row"], "login": x["login"], "column": label, "formula": x[key + "_formula"]})
        for key, label in (("pl", "profit and loss"), ("deposit", "deposit")):
            if x[key + "_text"]:
                out["text"].append({"row": x["row"], "login": x["login"], "column": label, "text": x[key + "_raw"]})
    return out


def compare_with_mt5(rows: list[dict], start, end) -> dict:
    """The workbook's P&L and deposit per login against the CRM's, read from MT5 for each group in the workbook. Needs the live MT5 connection."""
    out = {"different": [], "only_in_sheet": [], "only_in_crm": [], "groups": {}}
    seen = set()
    for name in sorted({x["group"] for x in rows}):
        sheet = group_sheet.build(name, start, end, None)
        if sheet.get("error"):
            out["groups"][name] = sheet["error"]
            continue
        mine = {r["login"]: r for r in sheet["rows"]}
        out["groups"][name] = f"{len(mine)} accounts in the CRM"
        for x in (x for x in rows if x["group"] == name):
            seen.add(x["login"])
            r = mine.get(x["login"])
            if r is None:
                out["only_in_sheet"].append(x["login"])
                continue
            for key, label in (("pl", "profit and loss"), ("deposit", "deposit")):
                if r[key] != x[key]:
                    out["different"].append({"row": x["row"], "login": x["login"], "column": label, "sheet": x[key], "crm": r[key], "difference": r[key] - x[key]})
        out["only_in_crm"] += sorted(l for l, r in mine.items() if l not in {x["login"] for x in rows} and (r["pl"] != 0 or r["deposit"] != 0))
    return out
