"""The A-book and B-book tables of the All MT5 accounts page: one row for each account, like an Excel sheet, and the CSV of the same table.

A pure account (its group is mapped to one book) is shown whole. A mixed account is split deal by deal (the same way as the book totals above the
table), so it appears in BOTH tables with only its trading columns: the columns about the account as a whole (deposits, withdrawals, other,
balances) cannot be split between books and are left empty on those lines. The trading columns of a table therefore add up to its book line of
the summary block, to the cent."""

from __future__ import annotations

SIDE_NAMES = {"a": "A-book", "b": "B-book"}
# (key, heading) in the order of the sheet; the trading keys come first of the money columns
COLUMNS = [("login", "Login"), ("name", "Name"), ("group", "Group"), ("kind", "Kind of line"), ("deposits", "Deposits"), ("withdrawals", "Withdrawals"),
           ("gross", "Trade profit"), ("swap", "Swap"), ("comm_only", "Commission"), ("fees", "Fees"), ("other", "Other"), ("open", "Balance at start"),
           ("close", "Balance at end"), ("result", "Client result"), ("company", "Company result"), ("spread", "Spread (memo)"), ("slippage", "Slippage (memo)"),
           ("lots", "Lots"), ("credit_in", "Credit given"), ("credit_out", "Credit removed"), ("diff", "Difference (check)")]
MONEY_KEYS = ("deposits", "withdrawals", "gross", "swap", "comm_only", "fees", "other", "open", "close", "result", "company", "spread", "lots", "credit_in", "credit_out", "diff")
ACCOUNT_KEYS = ("deposits", "withdrawals", "other", "open", "close", "credit_in", "credit_out", "diff")      # about the whole account: not split between books


def book_table(closed, side: str, name_of) -> dict:
    """{"rows", "total", "groups", "accounts"} for one book ("a" or "b") from the accounts that have a balance at both ends of the dates (the same
    accounts as the 'Account by account' table). name_of(r) gives the name to show."""
    want = side.upper()
    rows = []
    for r in closed:
        f, cl, book = r["period"], r["close"], r["book"]
        pure = book in ("A", "B")
        if pure and book != want:
            continue
        if pure:
            part = {"gross": f["gross"], "swap": f["swap"], "comm_only": f["commission"], "fees": f["fees"], "lots": f["lots"], "spread": f["spread"]}
        else:                                      # mixed or book not set: the deals with a liquidity provider price are A-book, the rest B-book
            a = {"gross": f["a_gross"], "swap": f["a_swap"], "fees": f.get("a_fees", 0.0), "lots": f["a_lots"], "spread": f["a_spread"]}
            a["comm_only"] = f["a_commission"] - a["fees"]
            if want == "A":
                part = a
            else:
                whole = {"gross": f["gross"], "swap": f["swap"], "comm_only": f["commission"], "fees": f["fees"], "lots": f["lots"], "spread": f["spread"]}
                part = {k: whole[k] - a[k] for k in whole}
            if not any(abs(part[k]) > 1e-9 for k in part):
                continue
        result = part["gross"] + part["swap"] + part["comm_only"] + part["fees"]
        row = {"login": r["login"], "name": name_of(r), "group": r["group"], "kind": "whole account" if pure else f"mixed account: {SIDE_NAMES[side]} part only", "mixed": not pure,
               **part, "result": result, "company": -result}
        if pure:
            other = f.get("other_deals", cl["other"])
            walk = cl["open"] + f["deposits"] - f["withdrawals"] + f["pl"] + other
            row.update(deposits=f["deposits"], withdrawals=f["withdrawals"], other=other, open=cl["open"], close=cl["balance"], credit_in=f["credit_in"],
                       credit_out=f["credit_out"], diff=cl["balance"] - walk)
        else:
            row.update({k: None for k in ACCOUNT_KEYS})
        rows.append(row)
    for row in rows:
        for k in MONEY_KEYS:
            if row[k] is not None:
                row[k] = round(row[k], 4 if k == "lots" else 2) + 0.0
    total = {k: round(sum(x[k] or 0.0 for x in rows), 4 if k == "lots" else 2) + 0.0 for k in MONEY_KEYS}
    rows.sort(key=lambda x: (x["group"], x["login"]))
    return {"side": side, "label": SIDE_NAMES[side], "rows": rows, "total": total, "groups": len({x["group"] for x in rows}), "accounts": len(rows),
            "mixed": sum(1 for x in rows if x["mixed"])}


def with_slippage(table: dict, per_login: dict | None, complete: bool) -> None:
    """Put the slippage memo of this book on each row (per_login: {login: money} of this book, from what the bridge gave)."""
    for x in table["rows"]:
        x["slippage"] = round(per_login.get(str(x["login"]), 0.0), 2) + 0.0 if per_login is not None else None
    table["slip_total"] = round(sum(x["slippage"] or 0.0 for x in table["rows"]), 2) + 0.0 if per_login is not None else None
    table["slip_complete"] = complete


def csv_rows(table: dict, period) -> list[list]:
    """The CSV as a list of lines: header, one line for each account, the total line, then a few lines saying what the figures are."""
    heads = [h if k not in ("open", "close") else f"Balance on {period[0] if k == 'open' else period[1]:%d %b %Y}" for k, h in COLUMNS]
    out = [heads]
    for x in table["rows"]:
        out.append([("" if x.get(k) is None else x[k]) for k, _ in COLUMNS])
    t = table["total"]
    out.append(["TOTAL", f"{table['accounts']} line(s)", f"{table['groups']} group(s)", ""] + [("" if k in ("slippage",) and table.get("slip_total") is None else (table.get("slip_total") if k == "slippage" else t[k])) for k, _ in COLUMNS[4:]])
    out.append([])
    for key, value in (("Report", f"{table['label']} by account, from the CRM"), ("Dates", f"{period[0]:%Y-%m-%d} to {period[1]:%Y-%m-%d} (MT5 server days)"),
                       ("Client result", "trade profit + swap + commission + fees; the company result is the other side of it"),
                       ("Mixed accounts", "a mixed account is split deal by deal and shows only its trading columns here; its deposits, withdrawals, other and balances are in the all-accounts table"),
                       ("Memos", "Spread and slippage are approximate and are in no total. The spread is inside the trade profit."),
                       ("Slippage", "market orders, each client order added up from its legs; " + ("complete" if table.get("slip_complete") else "NOT complete: wait on the page until it has read all days, then download again"))):
        out.append([key, value])
    return out


def spread_detail(closed, side: str, name_of) -> dict:
    """The spread memo of one book as the symbols it was worked out on and the accounts: [{symbol, deals, lots, spread, accounts}] and
    [{login, name, group, deals, lots, spread}]. A mixed account's deals are split by whether MT5 recorded a liquidity provider price (A-book) or not.
    The spread of the lines adds up to the book's spread of the summary block."""
    want = side.upper()
    by_symbol: dict[str, dict] = {}
    accounts = []
    for r in closed:
        f, book = r["period"], r["book"]
        pure = book in ("A", "B")
        if pure and book != want:
            continue
        deals = lots = spread = 0.0
        for symbol, s in (f.get("symbols") or {}).items():
            if pure:
                part = (s["deals"], s["lots"], s["spread"])
            elif want == "A":
                part = (s["a_deals"], s["a_lots"], s["a_spread"])
            else:
                part = (s["deals"] - s["a_deals"], s["lots"] - s["a_lots"], s["spread"] - s["a_spread"])
            if not part[0]:
                continue
            row = by_symbol.setdefault(symbol, {"symbol": symbol, "deals": 0, "lots": 0.0, "spread": 0.0, "logins": set()})
            row["deals"] += part[0]
            row["lots"] += part[1]
            row["spread"] += part[2]
            row["logins"].add(r["login"])
            deals, lots, spread = deals + part[0], lots + part[1], spread + part[2]
        if deals:
            accounts.append({"login": r["login"], "name": name_of(r), "group": r["group"], "deals": int(deals), "lots": round(lots, 2) + 0.0, "spread": round(spread, 2) + 0.0, "mixed": not pure})
    symbols = [{"symbol": s["symbol"], "deals": int(s["deals"]), "lots": round(s["lots"], 2) + 0.0, "spread": round(s["spread"], 2) + 0.0, "accounts": len(s["logins"])}
               for s in by_symbol.values()]
    symbols.sort(key=lambda x: (-x["spread"], x["symbol"]))
    accounts.sort(key=lambda x: (-x["spread"], x["login"]))
    total = {"deals": sum(x["deals"] for x in symbols), "lots": round(sum(x["lots"] for x in symbols), 2) + 0.0, "spread": round(sum(x["spread"] for x in symbols), 2) + 0.0}
    return {"kind": "spread", "side": side, "label": SIDE_NAMES[side], "symbols": symbols, "accounts": accounts, "total": total}


def spread_csv_rows(detail: dict, period) -> list[list]:
    """The spread drill-down as CSV lines: the symbols, then the accounts, each with its total line, then what the figures are."""
    out = [[f"{detail['label']}: spread (memo) by symbol"], ["Symbol", "Deals", "Lots", "Spread (memo)", "Accounts"]]
    out += [[x["symbol"], x["deals"], x["lots"], x["spread"], x["accounts"]] for x in detail["symbols"]]
    t = detail["total"]
    out += [["TOTAL", t["deals"], t["lots"], t["spread"], ""], [], [f"{detail['label']}: spread (memo) by account"], ["Login", "Name", "Group", "Deals", "Lots", "Spread (memo)", "Kind of line"]]
    out += [[x["login"], x["name"], x["group"], x["deals"], x["lots"], x["spread"], "mixed account: this book's part" if x["mixed"] else "whole account"] for x in detail["accounts"]]
    out += [["TOTAL", f"{len(detail['accounts'])} account(s)", "", t["deals"], t["lots"], t["spread"], ""], [],
            ["Report", f"{detail['label']} spread by symbol and account, from the CRM"], ["Dates", f"{period[0]:%Y-%m-%d} to {period[1]:%Y-%m-%d} (MT5 server days)"],
            ["Memo", "Estimated, includes our markup: half the bid-ask gap on each deal. It is inside the trade profit and is in no total."]]
    return out
