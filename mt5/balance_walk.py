"""The balance walk of every account against MT5, to the cent. Pure functions: rows in, plain figures out. Reads nothing by itself.

For each real USD account that has a balance at both ends of the dates:

    balance at the start + deposits - withdrawals + trade profit + swap + commission + fees + other = balance at the end

* "other" is counted from MT5's own deals (charges, corrections, bonus, dividends, tax ...), NOT worked out as the figure that makes the walk balance.
  So the difference of the walk can really be non-zero: it then means a deal was missed, counted twice, or sits on the edge of a day.
* Credit is kept apart (given / removed). It moves the credit, not the balance, and is in no line of the walk.
* The balance at the start and at the end are what the page shows (the balance now minus every deal MT5 booked since) and are also compared with MT5's
  own end-of-day reports (the independent source), where the report is there.
"""

from __future__ import annotations

from datetime import datetime, time, timezone

from mt5.period import balance_statement, blank, cents

TOL = 0.005                 # half a cent: figures are rounded to the cent, so anything smaller is rounding of the same number


def account_walk(r: dict, fig: dict, ch_end: dict, ch_open: dict, first, last) -> dict | None:
    """One account's walk, or None when it was opened after the last day. r: {login, balance, registration, group, book}; fig, ch_end, ch_open as the
    page reads them (mt5.period)."""
    zero = {"balance": 0.0, "credit": 0.0}
    day_start = datetime.combine(first, time.min, tzinfo=timezone.utc)
    day_end = datetime.combine(last, time.max, tzinfo=timezone.utc)
    got = balance_statement(r["balance"], r["registration"], (ch_end or zero)["balance"], (ch_open or zero)["balance"], fig, day_start, day_end)
    if got is None:
        return None
    opening, closing, plug = got
    other = fig.get("other_deals", plug)
    walk = round(opening + fig["deposits"] - fig["withdrawals"] + fig["gross"] + fig["swap"] + fig["commission"] + fig["fees"] + other, 2)
    return {"login": r["login"], "group": r["group"], "book": r["book"], "open": opening, "close": closing, "deposits": fig["deposits"], "withdrawals": fig["withdrawals"],
            "gross": fig["gross"], "swap": fig["swap"], "commission": fig["commission"], "fees": fig["fees"], "other": other, "plug": plug,
            "credit_in": fig["credit_in"], "credit_out": fig["credit_out"], "walk": walk, "diff": round(closing - walk, 2) + 0.0,
            "other_by_action": dict(fig.get("other_by_action") or {})}


def reconcile(accounts: list[dict], figures: dict, after_end: dict, after_open: dict, first, last, report_open: dict | None = None, report_close: dict | None = None) -> dict:
    """Walk every account and compare with MT5's reports. accounts: the rows of the page (real, USD, demo left out by the caller). report_open and
    report_close: {login: balance} from MT5's daily reports for the day before the first day and for the last day (None = not read)."""
    rows, skipped = [], 0
    for r in accounts:
        w = account_walk(r, figures.get(r["login"]) or blank(), after_end.get(r["login"]), after_open.get(r["login"]), first, last)
        if w is None:
            skipped += 1
            continue
        for key, rep in (("open", report_open), ("close", report_close)):
            if rep is None:
                w[f"mt5_{key}"] = w[f"diff_{key}"] = None
            elif r["login"] in rep:
                w[f"mt5_{key}"] = round(rep[r["login"]], 2)
                w[f"diff_{key}"] = round(w[key] - rep[r["login"]], 2) + 0.0
            else:
                w[f"mt5_{key}"], w[f"diff_{key}"] = None, None                    # MT5 has no report of that account on that day
        w["diff_walk_mt5"] = None if w["mt5_close"] is None else round(w["walk"] - w["mt5_close"], 2) + 0.0     # the independent check: the walk against MT5's own closing balance
        rows.append(w)
    return {"rows": rows, "skipped_opened_later": skipped, "totals": _totals(rows), "checks": _checks(rows, report_open is not None, report_close is not None)}


KEYS = ("open", "deposits", "withdrawals", "gross", "swap", "commission", "fees", "other", "plug", "credit_in", "credit_out", "walk", "close", "diff")


def _totals(rows) -> dict:
    return {k: round(sum(x[k] for x in rows), 2) + 0.0 for k in KEYS}


def _checks(rows, have_open: bool, have_close: bool) -> list[dict]:
    """The report table: check, expected, actual, difference, status. Expected is MT5's (or the walk's); actual is the page's."""
    t = _totals(rows)
    out = []

    def add(check, expected, actual, note=""):
        diff = None if expected is None or actual is None else round(actual - expected, 2) + 0.0
        out.append({"check": check, "expected": expected, "actual": actual, "difference": diff, "status": "not read" if diff is None else "pass" if abs(diff) < TOL else "FAIL", "note": note})

    add("Balance walk, all accounts: walk against the balance at the end", t["close"], t["walk"], f"{len(rows)} accounts")
    bad = [x for x in rows if abs(x["diff"]) >= TOL]
    add("Balance walk, accounts that do not add up (count)", 0, len(bad), "each one is listed below")
    add("Other: counted from MT5's deals against the balancing figure", t["plug"], t["other"])
    if have_open:
        both = [x for x in rows if x["mt5_open"] is not None]
        add("Balance at the start: the page against MT5's report", round(sum(x["mt5_open"] for x in both), 2), round(sum(x["open"] for x in both), 2), f"{len(both)} of {len(rows)} accounts have a report")
    if have_close:
        both = [x for x in rows if x["mt5_close"] is not None]
        add("Balance at the end: the page against MT5's report", round(sum(x["mt5_close"] for x in both), 2), round(sum(x["close"] for x in both), 2), f"{len(both)} of {len(rows)} accounts have a report")
        add("Balance walk against MT5's report at the end (independent)", round(sum(x["mt5_close"] for x in both), 2), round(sum(x["walk"] for x in both), 2))
    return out


def causes(x: dict) -> list[str]:
    """Plain words about why one account may not add up, from the figures only (a hint to look at, not a verdict)."""
    why = []
    if abs(x["diff"]) >= TOL:
        if abs(x["other"] - x["plug"]) >= TOL:
            why.append(f"the balance moved by {x['plug']:,.2f} that is not trade, deposit or withdrawal, but MT5's charge/correction/bonus deals add up to {x['other']:,.2f}: a deal of another kind, or a deal on the edge of a day")
        else:
            why.append("deals counted in the trading or deposit columns do not match what moved the balance (a deal counted twice or missed)")
    if x.get("diff_open") not in (None, 0.0) and abs(x["diff_open"]) >= TOL:
        why.append(f"the opening balance differs from MT5's report by {x['diff_open']:,.2f}: a deal on the edge of the first day, or the report is stamped on the other day")
    if x.get("diff_close") not in (None, 0.0) and abs(x["diff_close"]) >= TOL:
        why.append(f"the closing balance differs from MT5's report by {x['diff_close']:,.2f}: a deal after the last day was counted before it (clock edge), or the report is stamped on the other day")
    if x.get("mt5_close") is None and x.get("mt5_open") is None:
        why.append("MT5 has no daily report of this account for these days, so only the walk could be checked")
    return why


ACTION_NAMES = {0: "buy", 1: "sell", 2: "balance", 3: "credit", 4: "charge", 5: "correction", 6: "bonus", 7: "commission", 8: "commission daily", 9: "commission monthly",
                10: "agent daily", 11: "agent monthly", 12: "interest", 13: "buy cancelled", 14: "sell cancelled", 15: "dividend", 16: "dividend franked", 17: "tax", 18: "agent", 19: "so compensation", 20: "so compensation credit"}


def deal_lines(deals, first_ts: int, last_ts: int) -> dict:
    """One account's deals as they are, to 6 decimals, for the days: the lines, the sums of each part, and the same sums as the walk makes them (each part
    rounded to the cent on its own). A small difference between the two is rounding: the walk adds up parts that were each rounded, MT5's balance does not.
    Deals after the last day are listed apart (they move the balance now, not the balance at the end of the days)."""
    inside = sorted((d for d in deals if first_ts <= d.time <= last_ts), key=lambda d: (d.time, d.ticket))
    after = sorted((d for d in deals if d.time > last_ts), key=lambda d: (d.time, d.ticket))
    lines = []
    for d in inside:
        total = d.profit + d.swap + d.commission + d.fee
        lines.append({"time": d.time, "ticket": d.ticket, "action": ACTION_NAMES.get(d.action, str(d.action)), "symbol": d.symbol, "lots": d.volume_lots, "profit": d.profit,
                      "swap": d.swap, "commission": d.commission, "fee": d.fee, "total": total, "credit": d.action in (3, 20)})
    money = [x for x in lines if not x["credit"]]
    parts = {k: sum(x[k] for x in money) for k in ("profit", "swap", "commission", "fee")}
    raw_total = sum(x["total"] for x in money)
    each_rounded = sum(round(x["total"], 2) for x in money)
    as_booked = sum(x["profit"] + x["swap"] + cents(x["commission"]) + x["fee"] for x in money)       # the commission to the cent for each deal, as MT5 books it
    parts_rounded = sum(round(v, 2) for v in parts.values())
    return {"lines": lines, "after": [{"time": d.time, "ticket": d.ticket, "action": ACTION_NAMES.get(d.action, str(d.action)), "total": d.profit + d.swap + d.commission + d.fee} for d in after],
            "parts": parts, "raw_total": raw_total, "each_deal_rounded": round(each_rounded, 2), "as_mt5_books": round(as_booked, 2), "parts_rounded": round(parts_rounded, 2), "money_deals": len(money)}


def without_end_report(rows) -> list[dict]:
    """The walked accounts that have no MT5 report for the last day: login, group, the balance at the end and the walk difference, most negative balance first."""
    out = [{"login": x["login"], "group": x["group"], "book": x["book"], "close": x["close"], "open": x["open"], "diff": x["diff"]} for x in rows if x.get("mt5_close") is None]
    out.sort(key=lambda x: (x["close"], x["login"]))
    return out
