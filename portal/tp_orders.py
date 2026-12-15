"""TP deals grouped by client order, against MT5's own deals, and the slippage per order. Pure functions: rows in, plain figures out. Read only.

Why by order: the Trade Processor splits one client order into several LP executions (one TP row each, for example 60 percent to an A-book liquidity
provider and 40 percent to the B-book), while MT5 shows ONE deal for the order ("Accumulate LP deals"). So a single TP row is not comparable with
an MT5 deal; the rows of the order together are. The rows are linked to the MT5 deal by the MT5 deal number (TP PlatformEntityID = MT5 Deal), and to
the client order by the MT5 order number that GetDealsData gives for that deal.

Slippage per TP row (leg): buy = execution price - request price, sell = request price - execution price (positive = worse for the client), times the
row's volume in units and the USD rate. The legs of an order stay separate per book; the order's total is their sum. A TP row counts once, by its ID.
"""

from __future__ import annotations

from collections import defaultdict

from portal.tp_api import BOOKS, MARKET_ORDERS, _deal_no, _number

LABEL = "pending Tools for Brokers confirmation"
TOL_LOTS = 0.0001
EPS = 1e-9
SHOWN = 30                                  # mismatched orders listed in full (the count is always the whole set)


def _text(v):
    return None if v is None or str(v).strip() == "" else str(v).strip()


def _lots(row):
    vol, size = _number(row.get("Volume")), _number(row.get("ContractSize"))
    return vol / size if vol is not None and size else None


def _gap(row):
    asked, got = _number(row.get("PlatformRequestPrice")), _number(row.get("PlatformExecutionPrice"))
    if not asked or not got:
        return None
    return (got - asked) if str(row.get("Direction", "")).lower() == "buy" else (asked - got)


def _label(books: set) -> str:
    return "A+B" if books == {"a", "b"} else "A" if books == {"a"} else "B" if books == {"b"} else "other"


def _kind(total: float) -> str:
    return "worse" if total > EPS else "better" if total < -EPS else "same"


def analyse(tp_rows: list[dict], mt5_rows: list[dict], mt5_deals: dict, example: str = "900803") -> dict:
    """mt5_rows: GetDealsData rows. mt5_deals: {MT5 deal number: {"lots", "price", "digits"}} as MT5 itself holds them (one deal per order fill)."""
    seen, rows, repeated = set(), [], 0
    for r in tp_rows:                                       # a TP row counts once, whatever the day windows returned
        key = _text(r.get("ID"))
        if key is not None and key in seen:
            repeated += 1
            continue
        if key is not None:
            seen.add(key)
        rows.append(r)

    gd_orders, gd_rows, gd_lots = defaultdict(set), defaultdict(int), defaultdict(float)
    for m in mt5_rows:
        t = _deal_no(m.get("Deal"))
        if t is None:
            continue
        gd_rows[t] += 1
        gd_lots[t] += _number(m.get("LotVolume")) or 0.0
        if _text(m.get("Order")):
            gd_orders[t].add(_text(m.get("Order")))
    conflict = sum(1 for v in gd_orders.values() if len(v) > 1)

    orders: dict[str, dict] = {}
    for r in rows:
        t = _deal_no(r.get("PlatformEntityID"))
        if t is not None and gd_orders.get(t):
            order, linked = sorted(gd_orders[t])[0], True
        else:
            order, linked = (f"deal {t}" if t is not None else f"row {_text(r.get('ID'))}"), False
        o = orders.setdefault(order, {"order": order, "rows": [], "tickets": set(), "linked": linked})
        o["rows"].append(r)
        o["linked"] = o["linked"] and linked
        if t is not None:
            o["tickets"].add(t)

    vol = {"orders": 0, "match": 0, "mismatch": 0, "no_mt5": 0, "no_contract": 0}
    per_label = defaultdict(lambda: dict(vol))
    per_rows = {"single": dict(vol), "multi": dict(vol)}
    mismatches, by_gd = [], {"checked": 0, "match": 0}
    for o in orders.values():
        lots = [_lots(r) for r in o["rows"]]
        o["tp_units"] = sum(_number(r.get("Volume")) or 0.0 for r in o["rows"])
        o["tp_lots"] = None if any(x is None for x in lots) else sum(lots)
        have = [mt5_deals.get(t) for t in sorted(o["tickets"])]
        o["mt5_lots"] = None if not have or any(h is None for h in have) else sum(h["lots"] for h in have)
        o["label"] = _label({BOOKS.get(int(_number(r.get("BookType")) or 0), "other") for r in o["rows"]})
        reason = ""
        if o["tp_lots"] is None:
            state, reason = "no_contract", "a TP row has no contract size"
        elif o["mt5_lots"] is None:
            state, reason = "no_mt5", "no MT5 deal found for the deal number in these dates (it may lie just outside them)" if o["tickets"] else "the TP row names no MT5 deal"
        elif abs(o["tp_lots"] - o["mt5_lots"]) <= TOL_LOTS:
            state = "match"
        else:
            state = "mismatch"
            reason = "TP rows add up to less than MT5" if o["tp_lots"] < o["mt5_lots"] else "TP rows add up to more than MT5"
            if len(o["tickets"]) > 1:
                reason += f" (the order has {len(o['tickets'])} MT5 deals)"
        o["state"], o["reason"] = state, reason
        for bucket in (vol_of(per_label, o["label"]), per_rows["single" if len(o["rows"]) == 1 else "multi"]):
            bucket["orders"] += 1
            bucket[state] += 1
        if state in ("mismatch", "no_mt5", "no_contract"):
            mismatches.append(o)
        if o["tickets"] and all(t in gd_lots for t in o["tickets"]) and o["tp_lots"] is not None:
            by_gd["checked"] += 1
            by_gd["match"] += 1 if abs(o["tp_lots"] - sum(gd_lots[t] for t in o["tickets"])) <= TOL_LOTS else 0
    mismatches.sort(key=lambda o: -abs((o["tp_lots"] or 0.0) - (o["mt5_lots"] or 0.0)))

    # the price MT5 shows for the deal against the volume-weighted price of the TP rows behind it
    price = {"checked": 0, "agree": 0}
    price_off = []
    by_ticket = defaultdict(list)
    for r in rows:
        t = _deal_no(r.get("PlatformEntityID"))
        if t is not None:
            by_ticket[t].append(r)
    for t, rs in by_ticket.items():
        d = mt5_deals.get(t)
        units = sum(_number(r.get("Volume")) or 0.0 for r in rs)
        prices = [(_number(r.get("PlatformExecutionPrice")), _number(r.get("Volume")) or 0.0) for r in rs]
        if d is None or d.get("digits", 0) <= 0 or d.get("price", 0) <= 0 or units <= 0 or any(p is None for p, _ in prices):
            continue
        avg = sum(p * v for p, v in prices) / units
        price["checked"] += 1
        if abs(avg - d["price"]) <= 0.5 * 10 ** -d["digits"] + 1e-12:
            price["agree"] += 1
        else:
            price_off.append({"ticket": t, "rows": len(rs), "tp_weighted": avg, "mt5": d["price"]})
    price_off.sort(key=lambda x: -abs(x["tp_weighted"] - x["mt5"]))

    # slippage, per leg, per order, per book
    left_out = 0
    for o in orders.values():
        o["legs"] = []
        for r in o["rows"]:
            book, gap = BOOKS.get(int(_number(r.get("BookType")) or 0)), _gap(r)
            if book is None or r.get("MtOrderType") not in MARKET_ORDERS or gap is None:
                left_out += 1
                continue
            units = _number(r.get("Volume")) or 0.0
            o["legs"].append({"tp": r.get("ID"), "book": book, "side": r.get("Direction"), "symbol": r.get("Symbol"), "type": r.get("MtOrderType"),
                              "request": _number(r.get("PlatformRequestPrice")), "executed": _number(r.get("PlatformExecutionPrice")), "gap": gap,
                              "units": units, "money": gap * units * (_number(r.get("UsdPriceConversionRate")) or 0.0)})
    slip = {"a": {"legs": 0, "orders": 0, "money": 0.0, "worse": 0, "better": 0, "same": 0},
            "b": {"legs": 0, "orders": 0, "money": 0.0, "worse": 0, "better": 0, "same": 0},
            "all": {"orders": 0, "money": 0.0, "worse": 0, "better": 0, "same": 0}}
    split = []
    for o in orders.values():
        if not o["legs"]:
            continue
        total = sum(x["money"] for x in o["legs"])
        o["slip_total"] = total
        slip["all"]["orders"] += 1
        slip["all"]["money"] += total
        slip["all"][_kind(total)] += 1
        for book in ("a", "b"):
            part = [x for x in o["legs"] if x["book"] == book]
            if part:
                s = slip[book]
                s["legs"] += len(part)
                s["orders"] += 1
                s["money"] += sum(x["money"] for x in part)
                s[_kind(sum(x["money"] for x in part))] += 1
        if {x["book"] for x in o["legs"]} == {"a", "b"}:
            split.append(o)
    for s in slip.values():
        s["money"] = round(s["money"], 2) + 0.0
    split.sort(key=lambda o: -abs(o["slip_total"]))

    example_order = orders.get(example)
    detail = None
    if example_order is not None:
        detail = {"order": example, "tp_rows": len(example_order["rows"]), "mt5_deals": [{"ticket": t, **mt5_deals[t]} for t in sorted(example_order["tickets"]) if t in mt5_deals],
                  "tp_lots": example_order["tp_lots"], "mt5_lots": example_order["mt5_lots"], "state": example_order["state"], "legs": example_order["legs"],
                  "tickets": len(example_order["tickets"])}
    return {"example_id": example, "fields": {"tp": sorted(rows[0]) if rows else [], "mt5": sorted(mt5_rows[0]) if mt5_rows else []},
            "rows": len(rows), "repeated": repeated, "orders": len(orders), "unlinked": sum(1 for o in orders.values() if not o["linked"]), "conflict": conflict,
            "volume": {"all": vol_total(per_label), "per_label": {k: v for k, v in sorted(per_label.items())}, "per_rows": per_rows},
            "mismatches": [_brief(o) for o in mismatches[:SHOWN]], "mismatch_count": len(mismatches), "by_getdealsdata": by_gd,
            "gd_rows_shared": sum(1 for n in gd_rows.values() if n > 1), "price": price, "price_off": price_off[:5],
            "slippage": slip, "left_out": left_out, "split": [_split_brief(o) for o in split[:3]], "split_count": len(split), "example": detail}


def vol_of(table, label):
    return table[label]


def vol_total(per_label) -> dict:
    out = {"orders": 0, "match": 0, "mismatch": 0, "no_mt5": 0, "no_contract": 0}
    for v in per_label.values():
        for k in out:
            out[k] += v[k]
    return out


def _brief(o) -> dict:
    return {"order": o["order"], "rows": len(o["rows"]), "tp_lots": o["tp_lots"], "mt5_lots": o["mt5_lots"], "label": o["label"], "reason": o["reason"],
            "difference": None if o["tp_lots"] is None or o["mt5_lots"] is None else round(o["tp_lots"] - o["mt5_lots"], 6)}


def _split_brief(o) -> dict:
    return {"order": o["order"], "legs": o["legs"], "total": round(o["slip_total"], 2)}


# ---------------------------------------------------------------- the words

def _n(x, nd=2):
    return "n/a" if x is None else f"{x:,.{nd}f}".rstrip("0").rstrip(".") if nd > 2 else f"{x:,.{nd}f}"


def render(r: dict, first, last) -> str:
    o = [f"TP deals by client order against MT5   {first} to {last}   [numbers {LABEL}]",
         "Rows are linked to the MT5 deal by the deal number and to the client order by the MT5 order number. Nothing was changed or stored.", ""]
    o.append(f"TP rows read: {r['rows']:,} (a row returned twice by the day windows is counted once: {r['repeated']:,} such rows). Client orders: {r['orders']:,}.")
    o.append(f"Orders with no MT5 order number found (grouped by deal number instead): {r['unlinked']:,}. MT5 deals that GetDealsData links to more than one order: {r['conflict']:,}.")
    o.append(f"GetDealsData rows that share one deal number (one row per LP execution): {r['gd_rows_shared']:,} deal numbers.")
    o.append(f"Field names only, no values. TP row: {', '.join(r['fields']['tp'])}")
    o.append(f"GetDealsData row: {', '.join(r['fields']['mt5'])}\n")
    v = r["volume"]
    o.append("1. Volume: the TP rows of an order added up, against the MT5 deal lots (tolerance 0.0001 lot)")
    o.append(_table(["Book of the order", "Orders", "Sum equals MT5", "Differs", "No MT5 deal", "No contract size"],
                    [[k, x["orders"], x["match"], x["mismatch"], x["no_mt5"], x["no_contract"]] for k, x in v["per_label"].items()]
                    + [["all", v["all"]["orders"], v["all"]["match"], v["all"]["mismatch"], v["all"]["no_mt5"], v["all"]["no_contract"]]]))
    o.append("   A+B = one client order with legs in both books. By number of TP rows (proportional orders have more than one):")
    o.append(_table(["TP rows in the order", "Orders", "Sum equals MT5", "Differs", "No MT5 deal"],
                    [[k, x["orders"], x["match"], x["mismatch"], x["no_mt5"]] for k, x in v["per_rows"].items()]))
    g = r["by_getdealsdata"]
    o.append(f"   For reference, the TP sum against GetDealsData's own lots added up per deal number: equal on {g['match']:,} of {g['checked']:,} orders.")
    p = r["price"]
    o.append(f"   Price: the volume-weighted TP execution price equals MT5's deal price (within half a point) on {p['agree']:,} of {p['checked']:,} deals.")
    for x in r["price_off"]:
        o.append(f"      deal {x['ticket']}: {x['rows']} TP row(s) weighted {x['tp_weighted']:.6g}, MT5 {x['mt5']:.6g}")
    o.append(f"\n   Orders where they differ or cannot be compared: {r['mismatch_count']:,}" + (f" (first {len(r['mismatches'])} by size of the difference)" if r["mismatch_count"] else ""))
    if r["mismatches"]:
        o.append(_table(["Order ID", "TP rows", "TP sum (lots)", "MT5 lots", "Difference", "Book", "Reason"],
                        [[m["order"], m["rows"], _n(m["tp_lots"], 6), _n(m["mt5_lots"], 6), _n(m["difference"], 6), m["label"], m["reason"]] for m in r["mismatches"]]))
    e = r["example"]
    o.append(f"\n   Example order {r['example_id']}:")
    if e is None:
        o.append("      not found among the TP rows of these dates.")
    else:
        o.append(f"      {e['tp_rows']} TP row(s), {e['tickets']} MT5 deal(s); TP sum {_n(e['tp_lots'], 6)} lots, MT5 {_n(e['mt5_lots'], 6)} lots. "
                 f"{'It has 2 TP rows and 1 MT5 deal, as expected.' if (e['tp_rows'], e['tickets']) == (2, 1) else 'It does NOT have 2 TP rows and 1 MT5 deal.'}")
        for d in e["mt5_deals"]:
            o.append(f"      MT5 deal {d['ticket']}: {d['lots']:g} lots at {d['price']:g}")
        for leg in e["legs"]:
            o.append(f"      TP {leg['tp']} {leg['book'].upper()}-book {leg['side']} {leg['type']}: {leg['units']:g} units, request {leg['request']:g}, executed {leg['executed']:g}, money {leg['money']:,.2f}")
    s = r["slippage"]
    o.append(f"\n2. Slippage per order (market orders; positive = worse for the client; memo, {LABEL})")
    o.append(_table(["", "Legs (TP rows)", "Orders", "Worse", "Better", "Same price", "Money USD"],
                    [["A-book legs", s["a"]["legs"], s["a"]["orders"], s["a"]["worse"], s["a"]["better"], s["a"]["same"], f"{s['a']['money']:,.2f}"],
                     ["B-book legs", s["b"]["legs"], s["b"]["orders"], s["b"]["worse"], s["b"]["better"], s["b"]["same"], f"{s['b']['money']:,.2f}"],
                     ["Client orders, all legs", "", s["all"]["orders"], s["all"]["worse"], s["all"]["better"], s["all"]["same"], f"{s['all']['money']:,.2f}"]]))
    o.append("   An order with legs in both books is counted once in each book's line (for that book's legs) and once in the client-order line (for all its legs).")
    o.append(f"   TP rows left out (not a market order, or no prices): {r['left_out']:,}.")
    o.append(f"\n3. Orders split between the books: {r['split_count']:,}")
    for sp in r["split"]:
        o.append(f"   Order {sp['order']}: client total {sp['total']:,.2f} USD")
        for leg in sp["legs"]:
            o.append(f"      {leg['book'].upper()}-book leg TP {leg['tp']}: {leg['side']} {leg['symbol']}, {leg['units']:g} units, request {leg['request']:g}, executed {leg['executed']:g}, money {leg['money']:,.2f}")
    o.append(f"\nAll figures above are {LABEL}: the aggregation rule (TP rows of an order against one accumulated MT5 deal) is not yet confirmed by them in writing.")
    return "\n".join(o)


def _table(head, lines) -> str:
    cols = [[str(x) for x in col] for col in zip(head, *lines)]
    widths = [max(len(x) for x in col) for col in cols]
    fmt = lambda row: "   " + " | ".join(str(c).ljust(w) for c, w in zip(row, widths))          # noqa: E731
    return "\n".join([fmt(head), "   " + "-+-".join("-" * w for w in widths), *[fmt(row) for row in lines]])
