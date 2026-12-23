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
KINDS = ("deposit_in_opening", "deposit", "withdrawal", "compensation", "pnl", "commission", "swap", "unread", "other")
KIND_LABEL = {"deposit_in_opening": "included in opening", "deposit": "deposit", "withdrawal": "withdrawal", "compensation": "PnL compensation", "pnl": "trade profit/loss", "commission": "commission",
              "swap": "swap", "unread": "rows not readable one by one (total only)", "other": "other (not classified)"}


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
                     "symbol": _symbol(r["Comment"]), "prev": int(r.get("Prev") or -1), "position_seq": int(r.get("Position Seq") or -1)})
    rows.sort(key=lambda x: x["seq"])
    return rows


def classify(row: dict, funded_through: date) -> str:
    """What a row is for the statement. The deposits of the funding day are already in the opening balance, so they are shown but not counted as deposits."""
    t, wallet, comment = row["type"].upper(), row["wallet"], row["comment"].lower()
    if t == "UNREAD":
        return "unread"
    if t == "GAP":                      # rows PrimeXM does not give one by one: the total is exact (from the wallet balances), the kind is the wallet's
        return {"pl": "pnl", "swap": "swap"}.get(wallet, "other")
    if t == "COMMISSION":
        return "commission"
    if t == "SWAP":
        return "swap"
    if t == "PL":
        return "pnl"
    if t == "API":
        if "compensation" in comment:
            return "compensation"
        if "withdraw" in comment and wallet.upper() == "USD":
            return "withdrawal"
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
        counted = sum((block[k] for k in ("deposit", "withdrawal", "compensation", "pnl", "commission", "swap", "unread", "other")), ZERO)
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
    if st["totals"]["unread"]:
        out.append(f"{cents(st['totals']['unread']):,.2f} is the total of rows PrimeXM does not give one by one yet (they share a millisecond with a later row). It is taken from PrimeXM's own balance, so it is not a second check.")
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
DAILY_COLUMNS = ["day", "opening", "trade_pnl", "commission", "swap", "compensation", "deposits", "withdrawals", "included_in_opening", "not_readable_one_by_one", "closing"]


def detail_rows(st: dict) -> list[dict]:
    """One line per source row: the CSV the user asked for (time, type, amount, commission, swap, profit, balance, equity, symbol, lots). Equity and lots are not in the wallet
    export: they stay empty. `balance` is the balance of the row's own wallet, as the export gives it."""
    out = []
    for d in st["days"]:
        for r in d["rows"]:
            k = r["kind"]
            note = " (includes rows PrimeXM did not give one by one)" if r.get("derived") else ""
            out.append({"day": d["date"].isoformat(), "time_utc": r["time"].strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], "seq": r["seq"], "type": KIND_LABEL[k], "amount": f"{r['amount']:.6f}",
                        "commission": f"{r['amount']:.6f}" if k == "commission" else "", "swap": f"{r['amount']:.6f}" if k == "swap" else "",
                        "profit": f"{r['amount']:.6f}" if k == "pnl" else "", "balance": f"{r['balance']:.6f}", "equity": "", "symbol": r["symbol"], "lots": "",
                        "ticket": r["ticket"], "wallet": r["wallet"], "comment": r["comment"] + note})
    return out


def daily_rows(st: dict) -> list[dict]:
    return [{"day": d["date"].isoformat(), "opening": f"{cents(d['opening']):.2f}", "trade_pnl": f"{cents(d['pnl']):.2f}", "commission": f"{cents(d['commission']):.2f}",
             "swap": f"{cents(d['swap']):.2f}", "compensation": f"{cents(d['compensation']):.2f}", "deposits": f"{cents(d['deposit']):.2f}", "withdrawals": f"{cents(d['withdrawal']):.2f}",
             "included_in_opening": f"{cents(d['deposit_in_opening']):.2f}", "not_readable_one_by_one": f"{cents(d['unread']):.2f}", "closing": f"{cents(d['closing']):.2f}"} for d in st["days"]]


def write_csv(path, columns, rows) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns)
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------------------------------------------------------------------------------------------------------
# Rows kept in the database -> the same rows the export gives.
#  * PrimeXM's wallet request gives the BALANCE of the wallet after each row (its `Amount` field is that balance as text, not the change). The change of a row is therefore the
#    balance after it minus the balance after the previous row of the same wallet: `amounts` works it out.
#  * The request returns one row per millisecond, so rows that share a millisecond with a later row (the daily 22:00 profit and swap rows) are not given. The sequence numbers
#    say how many are hidden: every number from 1 to the last is a wallet row or a position row. Every row says which row came before it in ITS wallet (`prev`, true for all
#    866 rows of the first export checked): when that is not the previous row read, hidden rows of the wallet lie between, and this row carries their change too: the total is
#    exact, the split between days and symbols is not.
#  * PrimeXM's own account balance settles what no later row has uncovered yet at the very end (`resolve`).
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------

TOLERANCE = Decimal("0.05")


def hidden_seqs(wallet_seqs, position_seqs) -> list[int]:
    """The sequence numbers that are neither a wallet row nor a position row (empty when no position history is known)."""
    wallet_seqs, position_seqs = set(wallet_seqs), set(position_seqs)
    if not position_seqs or not wallet_seqs:
        return []
    return sorted(set(range(1, max(wallet_seqs | position_seqs) + 1)) - wallet_seqs - position_seqs)


def amounts(rows: list[dict], hidden: list[int]) -> None:
    """Sets `amount` (the change of the wallet at this row) and `hidden_before` (0 when the row before it in its wallet was read; otherwise the hidden sequence numbers since the
    previous row read, at least 1) on every row, in place. Needs `seq`, `wallet`, `balance`, `prev` on each row."""
    from bisect import bisect_right
    before: dict[str, dict] = {}
    for r in sorted(rows, key=lambda x: x["seq"]):
        prev = before.get(r["wallet"])
        r["amount"] = r["balance"] - (prev["balance"] if prev else ZERO)
        lo = prev["seq"] if prev else 0
        r["hidden_before"] = 0 if r["prev"] == (prev["seq"] if prev else -1) else max(1, bisect_right(hidden, r["seq"] - 1) - bisect_right(hidden, lo))
        before[r["wallet"]] = r


def from_db(queryset) -> list[dict]:
    """The stored PrimexmRow or PrimexmExportRow rows as the dicts `build` takes."""
    return [{"account": r.account, "seq": r.seq, "time": r.time, "wallet": r.wallet, "type": r.type, "currency": r.currency, "balance": r.balance, "amount": r.amount,
             "comment": r.comment, "ticket": r.ticket, "symbol": _symbol(r.comment), "prev": r.prev, "hidden_before": getattr(r, "hidden_before", 0), "derived": getattr(r, "hidden_before", 0) > 0} for r in queryset]


def resolve(rows: list[dict], position_times: dict | None = None, live_balance: Decimal | None = None) -> tuple[list[dict], dict]:
    """The rows plus, when PrimeXM's account balance is given, one derived row for the rows at the very end that no later row has uncovered yet. Returns (rows, info)."""
    from bisect import bisect_right
    rows = sorted(rows, key=lambda r: r["seq"])
    position_times = position_times or {}
    hidden = hidden_seqs({r["seq"] for r in rows}, position_times)
    known = sorted({**position_times, **{r["seq"]: r["time"] for r in rows}}.items())
    known_seqs = [k for k, _ in known]
    info = {"hidden_rows": len(hidden), "merged_rows": sum(1 for r in rows if r.get("hidden_before")), "tail": ZERO, "tail_explained": None, "live_difference": None}
    out = list(rows)
    if live_balance is not None and rows:
        last_of: dict[str, dict] = {}
        for r in rows:
            last_of[r["wallet"]] = r
        tail = Decimal(live_balance) - sum((r["balance"] for r in last_of.values()), ZERO)
        info["live_difference"] = tail
        floor = min(r["seq"] for r in last_of.values())
        if abs(tail) > TOLERANCE:
            after = [h for h in hidden if h > floor]
            if after:                                     # rows are known to exist after the last row of some wallet: this is them
                i = bisect_right(known_seqs, after[0])
                last = rows[-1]
                out.append({"account": last["account"], "seq": last["seq"], "time": known[i][1] if i < len(known) else last["time"], "wallet": "unread", "type": "UNREAD",
                            "currency": last["currency"], "balance": tail, "amount": tail, "ticket": "", "symbol": "", "derived": True, "hidden_before": len(after),
                            "comment": "rows at the latest millisecond that PrimeXM does not give one by one: the total is PrimeXM's account balance minus the wallets read"})
                info["tail"], info["tail_explained"] = tail, True
            else:
                info["tail_explained"] = False            # a difference with no missing row to explain it: it does not reconcile
    out.sort(key=lambda r: (r["time"], r["seq"], 0 if r.get("derived") else 1))
    return out, info
