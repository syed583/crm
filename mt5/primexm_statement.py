"""PrimeXM wallet statement for one account (B2B), made from PrimeXM's wallet export (CSV) or from rows read by tools/primexm/PxmReader.exe. Read only: it only reads a file.

Every amount is an exact Decimal (the text of the file, never a float), every day is a UTC date (the times of the export end in Z), and every figure is cut to cents only
when it is shown. Rows of the export, one wallet each: USD (cash: deposits and COMMISSION), pl (PL: the daily profit adjustments, and an API row for a compensation),
swap (SWAP). The account balance is the three wallet balances added: the statement checks its own closing against that, and against the portal's closing figure.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0")
CENT = Decimal("0.01")
NOT_IN_HISTORY = "not in PrimeXM history"
KINDS = ("deposit_in_opening", "deposit", "compensation", "pnl", "commission", "swap", "other")
KIND_LABEL = {"deposit_in_opening": "included in opening", "deposit": "deposit", "compensation": "PnL compensation", "pnl": "trade profit/loss", "commission": "commission",
              "swap": "swap", "other": "other (not classified)"}


def cents(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def parse_time(text: str) -> datetime:
    text = text.strip().replace("Z", "+00:00")
    t = datetime.fromisoformat(text)
    return t.astimezone(timezone.utc) if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _symbol(comment: str) -> str:
    """'commission: XAUUSD|CASH_NOTIONAL|43652540|' -> XAUUSD; 'PnL adjustment: EURUSD|1.0' -> EURUSD; 'swap: GBPUSD|-0.0000522' -> GBPUSD."""
    if ": " not in comment:
        return ""
    head = comment.split(": ", 1)[1].split("|", 1)[0].strip()
    return head if head.replace(".", "").isalnum() else ""


def parse_export(source) -> list[dict]:
    """The rows of a PrimeXM wallet export (a path or the text), oldest first. Columns: Account, Seq, Prev, Time, Wallet, Type, Currency, Balance, Amount, Comment, Comment 2,
    Position Seq. A column that is missing is an error that says which one, never a silent zero."""
    text = source if "\n" in str(source) else open(source, encoding="utf-8-sig", newline="").read()
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    need = ("Account", "Seq", "Time", "Wallet", "Type", "Currency", "Balance", "Amount", "Comment")
    missing = [c for c in need if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError("the export has no column: " + ", ".join(missing))
    rows = []
    for r in reader:
        rows.append({"account": r["Account"], "seq": int(r["Seq"]), "time": parse_time(r["Time"]), "wallet": r["Wallet"], "type": r["Type"], "currency": r["Currency"],
                     "balance": Decimal(r["Balance"]), "amount": Decimal(r["Amount"]), "comment": r["Comment"], "ticket": (r.get("Comment 2") or "").strip(),
                     "symbol": _symbol(r["Comment"])})
    rows.sort(key=lambda x: x["seq"])
    return rows


def classify(row: dict, funded_through: date) -> str:
    """What a row is for the statement. The deposits of the funding day are already in the opening balance, so they are shown but not counted as deposits."""
    t, wallet, comment = row["type"].upper(), row["wallet"], row["comment"].lower()
    if t == "COMMISSION":
        return "commission"
    if t == "SWAP":
        return "swap"
    if t == "PL":
        return "pnl"
    if t == "API":
        if "compensation" in comment:
            return "compensation"
        if "deposit" in comment and wallet.upper() == "USD":
            return "deposit_in_opening" if row["time"].date() <= funded_through else "deposit"
    return "other"


def build(rows: list[dict], start: date, end: date, opening: Decimal, funded_through: date, opening_label: str = "", portal_closing: Decimal | None = None,
          expected_closing: Decimal | None = None, tolerance: Decimal = Decimal("0.05"), unverified_opening: Decimal | None = None) -> dict:
    """The statement from `start` to `end`: the opening entered by the user, one block per day from the first row, the totals, and the checks."""
    if not rows:
        raise ValueError("the export has no rows")
    accounts = {r["account"] for r in rows}
    currencies = {r["currency"] for r in rows}
    first_day = rows[0]["time"].date()
    in_range = [r for r in rows if start <= r["time"].date() <= end]
    for r in in_range:
        r["kind"] = classify(r, funded_through)
    days, run = [], Decimal(opening)
    wallets = {}
    by_day = {}
    for r in rows:
        by_day.setdefault(r["time"].date(), []).append(r)
    d = max(start, first_day)
    max_wallet_gap = ZERO
    while d <= end:
        todays = [r for r in by_day.get(d, [])]
        for r in todays:
            r.setdefault("kind", classify(r, funded_through))
        block = {k: ZERO for k in KINDS}
        for r in todays:
            block[r["kind"]] += r["amount"]
            wallets[r["wallet"]] = r["balance"]
        counted = sum((block[k] for k in ("deposit", "compensation", "pnl", "commission", "swap", "other")), ZERO)
        opening_day, run = run, run + counted
        wallet_total = sum(wallets.values(), ZERO) if wallets else None
        gap = abs(wallet_total - run) if wallet_total is not None else None
        if gap is not None and gap > max_wallet_gap:
            max_wallet_gap = gap
        days.append({"date": d, "opening": opening_day, "closing": run, **block, "rows": todays, "wallet_total": wallet_total, "wallet_gap": gap})
        d += timedelta(days=1)
    totals = {k: sum((x[k] for x in days), ZERO) for k in KINDS}
    closing = run
    result = {"accounts": sorted(accounts), "currencies": sorted(currencies), "rows": len(rows), "rows_in_range": len(in_range), "start": start, "end": end, "first_row": rows[0]["time"],
              "last_row": rows[-1]["time"], "opening": Decimal(opening), "opening_label": opening_label, "funded_through": funded_through, "days": days, "totals": totals,
              "closing": closing, "gap": ({"from": start, "to": first_day - timedelta(days=1), "text": NOT_IN_HISTORY} if start < first_day else None),
              "max_wallet_gap": max_wallet_gap, "unverified_opening": unverified_opening}
    checks = {"portal_closing": portal_closing, "expected_closing": expected_closing}
    if portal_closing is not None:
        checks["vs_portal"] = closing - portal_closing                         # exact: the cents shown are rounded from this
        checks["vs_portal_rounded"] = cents(closing) - portal_closing
        checks["ok"] = abs(checks["vs_portal"]) <= tolerance
    if expected_closing is not None:
        checks["vs_expected"] = cents(closing) - expected_closing
    result["checks"] = checks
    result["wallets_end"] = dict(wallets)
    return result


def flags(st: dict, notes: list[str] | None = None) -> list[str]:
    """What the reader must see and not be told is fine."""
    out = []
    labels = {r["comment"][:18] for d in st["days"] for r in d["rows"] if r["kind"] in ("deposit", "deposit_in_opening")}
    if any("automatic DEPOSIT" in x for x in labels):
        out.append("The deposit rows are labelled 'automatic DEPOSIT' in the PrimeXM data. Check them against PrimeXM or bank records: nothing here proves where the money came from.")
    if st["gap"]:
        g = st["gap"]
        out.append(f"{g['from']:%d %b %Y} to {g['to']:%d %b %Y}: {NOT_IN_HISTORY}. The API returned no row for these days, so no balance is shown for them.")
    out.append(f"The opening of {cents(st['opening']):,.2f} is a figure entered by the user, not a balance the API returned. PrimeXM history first shows money on {st['first_row']:%d %b %Y %H:%M} UTC.")
    if st["totals"]["deposit_in_opening"]:
        out.append(f"{cents(st['totals']['deposit_in_opening']):,.2f} of deposits on {st['funded_through']:%d %b %Y} are included in the opening, not counted again.")
    if st["totals"]["other"]:
        out.append(f"{cents(st['totals']['other']):,.2f} is in rows that are not deposit, compensation, profit, commission or swap: look at them.")
    c = st["checks"]
    if "vs_expected" in c and c["vs_expected"] != 0:
        t = st["totals"]
        by_type = cents(st["opening"]) + sum((cents(t[k]) for k in ("pnl", "commission", "swap", "compensation", "deposit", "other")), ZERO)
        out.append(f"The closing is {cents(st['closing']):,.2f} (exact {st['closing']:.6f}); the expected figure was {c['expected_closing']:,.2f}, difference {c['vs_expected']:,.2f}: this is rounding."
                   f" Rounding each total to cents first and then adding gives {by_type:,.2f}; adding the exact amounts and rounding once gives {cents(st['closing']):,.2f}. Both are shown, none hidden.")
    if st["max_wallet_gap"] > Decimal("0.0001"):
        out.append(f"The wallet balances in the file differ from the statement's closing by up to {st['max_wallet_gap']:.6f} on some day.")
    if st.get("unverified_opening") is not None:
        out.append(f"An earlier opening of about {st['unverified_opening']:,.2f} for {st['start'].day} {st['start']:%b %Y} was given: user-stated, not verified. It is not used in any calculation.")
    out.extend(notes or [])
    return out


DETAIL_COLUMNS = ["day", "time_utc", "seq", "type", "amount", "commission", "swap", "profit", "balance", "equity", "symbol", "lots", "ticket", "wallet", "comment"]
DAILY_COLUMNS = ["day", "opening", "trade_pnl", "commission", "swap", "compensation", "deposits", "included_in_opening", "closing"]


def detail_rows(st: dict) -> list[dict]:
    """One line per source row: the CSV the user asked for (time, type, amount, commission, swap, profit, balance, equity, symbol, lots). Equity and lots are not in the wallet
    export: they stay empty. `balance` is the balance of the row's own wallet, as the export gives it."""
    out = []
    for d in st["days"]:
        for r in d["rows"]:
            k = r["kind"]
            out.append({"day": d["date"].isoformat(), "time_utc": r["time"].strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], "seq": r["seq"], "type": KIND_LABEL[k], "amount": f"{r['amount']:.6f}",
                        "commission": f"{r['amount']:.6f}" if k == "commission" else "", "swap": f"{r['amount']:.6f}" if k == "swap" else "",
                        "profit": f"{r['amount']:.6f}" if k == "pnl" else "", "balance": f"{r['balance']:.6f}", "equity": "", "symbol": r["symbol"], "lots": "",
                        "ticket": r["ticket"], "wallet": r["wallet"], "comment": r["comment"]})
    return out


def daily_rows(st: dict) -> list[dict]:
    return [{"day": d["date"].isoformat(), "opening": f"{cents(d['opening']):.2f}", "trade_pnl": f"{cents(d['pnl']):.2f}", "commission": f"{cents(d['commission']):.2f}",
             "swap": f"{cents(d['swap']):.2f}", "compensation": f"{cents(d['compensation']):.2f}", "deposits": f"{cents(d['deposit']):.2f}",
             "included_in_opening": f"{cents(d['deposit_in_opening']):.2f}", "closing": f"{cents(d['closing']):.2f}"} for d in st["days"]]


def write_csv(path, columns, rows) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns)
        w.writeheader()
        w.writerows(rows)
