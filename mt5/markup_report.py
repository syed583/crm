"""A memo of the spread markup that the MT5 group symbol settings add on each deal. Read only; nothing is stored and nothing on the page uses it.

For each deal of a USD, non-demo account in the dates:

    markup in price = spread difference (points) x point size x the side's share      (a buy is filled at the ask, a sell at the bid)
    markup in USD   = markup in price x contract size x lots x the deal's USD rate

The spread difference and the bid/ask balance come from the symbol setting of the client's group that covers the symbol (the first setting whose
path matches, as in MT5); with "use default spread" on, they come from the symbol itself. The totals are a memo, not a result: they are labelled
unverified until Tools for Brokers confirm the settings.

What the balance number means is not written anywhere we could read, so it is not assumed: it is worked out from the one setting the owner knows
(EXAMPLE: 16 points, 8 bid / 8 ask). An entry whose bid and ask shares are not equal is listed but left out of the totals, because the direction of
its balance is not confirmed by that one example.
"""

from __future__ import annotations

from collections import defaultdict

from .markup import covers

LABEL = "UNVERIFIED, pending Tools for Brokers confirmation"
EXAMPLE = {"symbol": "XAUUSD.m", "diff": 16, "bid": 8, "ask": 8}      # a setting the owner knows
BOOK_BIT = 1                                                          # MTConGroupSymbol.EnPermissionsFlags.PERMISSION_BOOK: market depth on

# ways the stored balance number could split the spread difference: the bid share, from the stored number and the difference
INTERPRETATIONS = {
    "percent to bid": lambda raw, diff: raw / 100.0,
    "points to bid": lambda raw, diff: (raw / diff) if diff else None,
    "signed percent, 0 is even": lambda raw, diff: 0.5 + raw / 200.0,
}


# ---------------------------------------------------------------- reading (only GroupTotal, GroupNext, SymbolTotal, SymbolNext and plain attributes)

def read_groups(api, wanted: set[str]) -> dict[str, list[dict]]:
    """{group: [its symbol settings, in order]} for the groups asked for."""
    out = {}
    for i in range(api.GroupTotal()):
        g = api.GroupNext(i)
        name = str(g.Group)
        if name not in wanted:
            continue
        entries = []
        for j in range(g.SymbolTotal()):
            e = g.SymbolNext(j)
            flags = int(e.PermissionsFlags)
            entries.append({"path": str(e.Path), "diff_default": bool(e.SpreadDiffDefault), "diff": int(e.SpreadDiff),
                            "balance_default": bool(e.SpreadDiffBalanceDefault), "balance": int(e.SpreadDiffBalance),
                            "depth": bool(flags & BOOK_BIT), "depth_limit": int(e.BookDepthLimit)})
        out[name] = entries
    return out


def read_symbols(api) -> dict[str, dict]:
    """{symbol: its own specification}: path, digits, point, tick size and value, contract size, and its own spread difference and balance."""
    out = {}
    for i in range(api.SymbolTotal()):
        s = api.SymbolNext(i)
        out[str(s.Symbol)] = {"path": str(s.Path), "digits": int(s.Digits), "point": float(s.Point), "tick_size": float(s.TickSize), "tick_value": float(s.TickValue),
                              "contract": float(s.ContractSize), "diff": int(s.SpreadDiff), "balance": int(s.SpreadDiffBalance)}
    return out


# ---------------------------------------------------------------- working it out

def entry_for(entries: list[dict], symbol_path: str) -> dict | None:
    for e in entries:
        if covers(e["path"], symbol_path):
            return e
    return None


def effective(entry: dict, spec: dict) -> tuple[int, int]:
    """(spread difference, balance) that apply: the group's own, or the symbol's when the group says use the default."""
    return (spec["diff"] if entry["diff_default"] else entry["diff"], spec["balance"] if entry["balance_default"] else entry["balance"])


def calibrate(groups: dict[str, list[dict]], symbols: dict[str, dict]) -> dict:
    """Which way of reading the balance number reproduces the known example. {"name": the one reading, or None, "note": plain words, "raw": the numbers seen}."""
    spec = symbols.get(EXAMPLE["symbol"])
    if spec is None:
        return {"name": None, "raw": [], "note": f"The example symbol {EXAMPLE['symbol']} is not on the server's symbol list."}
    seen = set()
    for entries in groups.values():
        e = entry_for(entries, spec["path"])
        if e is not None and not e["diff_default"] and e["diff"] == EXAMPLE["diff"]:
            seen.add(e["balance"] if not e["balance_default"] else spec["balance"])
    if not seen:
        return {"name": None, "raw": [], "note": f"No group of these accounts has {EXAMPLE['symbol']} at {EXAMPLE['diff']} points with the default spread off."}
    want = EXAMPLE["bid"] / (EXAMPLE["bid"] + EXAMPLE["ask"])
    def close(got):
        return got is not None and abs(got - want) < 1e-9
    fits = [n for n, f in INTERPRETATIONS.items() if all(close(f(raw, EXAMPLE["diff"])) for raw in seen)]
    raw = sorted(seen)
    if len(fits) == 1:
        return {"name": fits[0], "raw": raw, "note": f"The stored balance {', '.join(map(str, raw))} on {EXAMPLE['symbol']} fits {EXAMPLE['bid']} bid / {EXAMPLE['ask']} ask only as '{fits[0]}'."}
    return {"name": None, "raw": raw, "note": f"The stored balance {', '.join(map(str, raw))} on {EXAMPLE['symbol']} does not point to one reading ({', '.join(fits) or 'none fits'})."}


def shares(raw: int, diff: int, name: str | None) -> tuple[float, float] | None:
    """(bid share, ask share), or None when the reading is not known or the number is outside 0 to 1."""
    if name is None:
        return None
    bid = INTERPRETATIONS[name](raw, diff)
    if bid is None or not -1e-9 <= bid <= 1 + 1e-9:
        return None
    return bid, 1 - bid


def _book(book: str, deal) -> str:
    return book if book in ("A", "B") else ("A" if deal.price_gateway > 0 else "B")      # a mixed or unmapped account: the deal decides


def build(groups: dict, symbols: dict, deals, accounts: dict, calibration: dict) -> dict:
    """The report as plain data. accounts: {login: {"group", "book", "currency", "kind"}}. Only buy and sell deals of USD, non-demo accounts count."""
    name = calibration["name"]
    rows: dict[tuple, dict] = {}
    missing: dict[str, set] = defaultdict(set)                  # symbol or group -> what is missing
    totals = {"A": {"deals": 0, "lots": 0.0, "usd": 0.0}, "B": {"deals": 0, "lots": 0.0, "usd": 0.0}}
    left_out = {"unconfirmed": {"deals": 0, "lots": 0.0}, "missing": {"deals": 0, "lots": 0.0}, "no_rate": {"deals": 0, "lots": 0.0}}
    used: dict[tuple, dict] = {}                                # (group, path) -> the setting a traded symbol met
    kinds: dict[str, dict[str, set]] = defaultdict(lambda: {"A": set(), "B": set()})
    for d in deals:
        acc = accounts.get(d.login)
        if d.action not in (0, 1) or acc is None or acc["currency"] != "USD" or acc["kind"] == "demo":
            continue
        book = _book(acc["book"], d)
        spec, entries = symbols.get(d.symbol), groups.get(acc["group"])
        key = (d.symbol, acc["group"], book)
        row = rows.setdefault(key, {"symbol": d.symbol, "group": acc["group"], "book": book, "deals": 0, "lots": 0.0, "usd": 0.0, "status": "", "diff": None, "point": None, "contract": None, "tick_size": None, "tick_value": None})
        row["deals"] += 1
        row["lots"] += d.volume_lots
        problem = ""
        if entries is None:
            problem = "the group's settings were not read"
            missing[f"group {acc['group']}"].add("settings not read")
        elif spec is None:
            problem = "the symbol is not on the server's symbol list"
            missing[d.symbol].add("not on the symbol list")
        else:
            gaps = [label for label, ok in (("digits", spec["digits"] > 0), ("contract size", spec["contract"] > 0)) if not ok]
            entry = entry_for(entries, spec["path"])
            if gaps:
                problem = "missing: " + ", ".join(gaps)
                missing[d.symbol].update(gaps)
            elif entry is None:
                problem = "no setting of the group covers the symbol"
                missing[d.symbol].add(f"no setting in group {acc['group']}")
            else:
                diff, raw = effective(entry, spec)
                point = 10.0 ** -spec["digits"]
                if abs(point - spec["point"]) > point * 1e-6:
                    problem = "the symbol's point does not match its digits"
                    missing[d.symbol].add("point does not match digits")
                else:
                    used[(acc["group"], entry["path"])] = dict(entry, group=acc["group"], diff_eff=diff, raw_eff=raw)
                    row.update(diff=diff, point=point, contract=spec["contract"], tick_size=spec["tick_size"], tick_value=spec["tick_value"])
                    split = shares(raw, diff, name) if diff else (0.5, 0.5)
                    kinds[d.symbol][book].add((acc["group"], diff, raw, entry["diff_default"]))
                    if split is None or abs(split[0] - 0.5) > 1e-9:
                        problem = "balance direction not confirmed (left out of the totals)"
                        left_out["unconfirmed"]["deals"] += 1
                        left_out["unconfirmed"]["lots"] += d.volume_lots
                    elif d.rate_profit <= 0:
                        problem = "the deal has no USD rate"
                        left_out["no_rate"]["deals"] += 1
                        left_out["no_rate"]["lots"] += d.volume_lots
                    else:
                        side = split[1] if d.action == 0 else split[0]                    # buy: ask share, sell: bid share
                        usd = diff * point * side * spec["contract"] * d.volume_lots * d.rate_profit
                        row["usd"] += usd
                        totals[book]["deals"] += 1
                        totals[book]["lots"] += d.volume_lots
                        totals[book]["usd"] += usd
        if problem:
            row["status"] = row["status"] or problem
            if "balance direction" not in problem and "no USD rate" not in problem:
                left_out["missing"]["deals"] += 1
                left_out["missing"]["lots"] += d.volume_lots
    same = []
    for symbol, by_book in kinds.items():
        a, b = {x[1:] for x in by_book["A"]}, {x[1:] for x in by_book["B"]}
        same.append((symbol, "only one book traded it" if not (a and b) else "same" if a == b else "different"))
    return {"rows": sorted(rows.values(), key=lambda r: -abs(r["usd"])), "totals": totals, "missing": {k: sorted(v) for k, v in missing.items()},
            "left_out": left_out, "settings": sorted(used.values(), key=lambda s: (s["group"], s["path"])), "same": sorted(same), "calibration": calibration}


# ---------------------------------------------------------------- the words

def render(report: dict, first, last, platform_note: str = "") -> str:
    cal = report["calibration"]
    out = [f"Spread markup memo, {first} to {last}   [{LABEL}]", "Worked out from the MT5 group settings and the deal counts. Nothing was changed or stored; the page does not use these numbers.", ""]
    out.append(f"How the balance number is read: {cal['note']}")
    out.append("Markup per side in price = spread difference x point size x share (buy: ask share, sell: bid share); in USD = that x contract size x lots x the deal's USD rate.")
    out.append("USD accounts only, demo left out. 'Use default spread' on means the symbol's own spread difference applies.")
    out.append("Tick size and tick value are shown for reference; the formula needs only digits (point size), contract size, the difference, the balance and the deal's rate,")
    out.append("so an empty tick value (usual on forex symbols) does not stop a symbol. A symbol is listed as missing when digits, contract size or the setting is missing.\n")
    out.append("1. Settings the traded symbols met (per group and symbol setting)")
    out.append(_table(["Group", "Symbol setting", "Default spread", "Spread diff (pt)", "Balance (stored)", "Bid share", "Ask share", "Market depth", "Depth limit (stored)"],
                      [[s["group"], s["path"], "on" if s["diff_default"] else "off", s["diff_eff"], s["raw_eff"] if not s["balance_default"] else f"{s['raw_eff']} (default)",
                        *_share_text(s["raw_eff"], s["diff_eff"], cal["name"]), "on" if s["depth"] else "off", s["depth_limit"]] for s in report["settings"]]))
    out.append("\n2. Markup per symbol and group (memo, USD)")
    out.append(_table(["Symbol", "Group", "Book", "Spread diff (pt)", "Point size", "Tick size", "Tick value", "Contract size", "Deals", "Lots", "Markup USD (memo)", "Note"],
                      [[r["symbol"], r["group"], r["book"], "" if r["diff"] is None else r["diff"], "" if r["point"] is None else f"{r['point']:.10f}".rstrip("0"),
                        "" if r["tick_size"] is None else f"{r['tick_size']:.10f}".rstrip("0"), "" if r["tick_value"] is None else f"{r['tick_value']:g}",
                        "" if r["contract"] is None else f"{r['contract']:g}", r["deals"], f"{r['lots']:,.2f}", f"{r['usd']:,.2f}", r["status"]] for r in report["rows"]]))
    out.append(f"\n3. Totals per book (memo, {LABEL})")
    for book, label in (("A", "A-book"), ("B", "B-book")):
        t = report["totals"][book]
        out.append(f"   {label}: {t['deals']:,} deals, {t['lots']:,.2f} lots, markup {t['usd']:,.2f} USD (memo)")
    lo = report["left_out"]
    out.append(f"   Left out of these totals: {lo['unconfirmed']['deals']:,} deals ({lo['unconfirmed']['lots']:,.2f} lots) on settings whose balance direction is not confirmed; "
               f"{lo['missing']['deals']:,} deals ({lo['missing']['lots']:,.2f} lots) with a missing value; {lo['no_rate']['deals']:,} deals without a USD rate.")
    out.append("\n4. Symbols and groups with missing values (no markup was worked out for them)")
    out += [f"   {k}: {', '.join(v)}" for k, v in sorted(report["missing"].items())] or ["   none"]
    out.append("\n5. Do A-book and B-book deals use the same markup setting?")
    out.append("   The setting is stored per group, not per book: it covers every account of the group, whether the group is A-book or B-book. That is how MT5 keeps it;")
    out.append("   that it reaches A-book deals in the same way, and whether the liquidity provider side adds its own markup, are questions for Tools for Brokers.")
    kinds = [k for _, k in report["same"]]
    out.append(f"   Per symbol, comparing the settings met by A-book groups with those met by B-book groups: same {kinds.count('same')}, different {kinds.count('different')}, "
               f"traded in one book only {kinds.count('only one book traded it')}.")
    out += [f"   different: {s}" for s, k in report["same"] if k == "different"][:20]
    out.append(f"\nAll markup figures above are {LABEL}.")
    return "\n".join(out)


def _share_text(raw: int, diff: int, name: str | None) -> list[str]:
    s = shares(raw, diff, name) if diff else (0.5, 0.5)
    return ["not known", "not known"] if s is None else [f"{s[0]:.0%}", f"{s[1]:.0%}"]


def _table(head: list, lines: list[list]) -> str:
    if not lines:
        return "   (none)"
    cols = [[str(x) for x in col] for col in zip(head, *lines)]
    widths = [max(len(x) for x in col) for col in cols]
    fmt = lambda row: "   " + " | ".join(str(c).ljust(w) for c, w in zip(row, widths))          # noqa: E731
    return "\n".join([fmt(head), "   " + "-+-".join("-" * w for w in widths), *[fmt(r) for r in lines]])
