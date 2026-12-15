"""Cross-check of the trade bridge's deals against MT5's own record of the same deals, and of the slippage figure. Pure functions: rows in, plain figures out.

TP rows come from GetDeals (one per LP execution), MT5 rows from GetDealsData. They are matched on the MT5 deal number (TP: PlatformEntityID, MT5: Deal).
Nothing here talks to the bridge, to MT5 or to the database."""

from __future__ import annotations

from datetime import datetime, timezone
from statistics import median

from portal.tp_api import BOOKS, _number, slippage

SAMPLE = 5


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _epoch(value):
    """Seconds since 1970 (UTC) from a number or an ISO text, else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value / 1000 if value > 1e11 else float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "")).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            return None
    return None


def _book(row) -> str:
    return BOOKS.get(_int(row.get("BookType")) or 0, "other")


def _side(row) -> int:
    return 1 if str(row.get("Direction", "")).lower() == "buy" else -1


def cross_check(tp_rows: list[dict], mt5_rows: list[dict]) -> dict:
    mt5 = {}
    for r in mt5_rows:
        key = _int(r.get("Deal"))
        if key is not None:
            mt5[key] = r
    pairs, tp_unmatched = [], 0
    for t in tp_rows:
        m = mt5.get(_int(t.get("PlatformEntityID")))
        if m is None:
            tp_unmatched += 1
        else:
            pairs.append((t, m))
    used = {_int(t.get("PlatformEntityID")) for t, _ in pairs}
    out = {"tp_rows": len(tp_rows), "mt5_rows": len(mt5_rows), "matched": len(pairs), "tp_unmatched": tp_unmatched, "mt5_unmatched": sum(1 for k in mt5 if k not in used)}

    # 1. the price the platform recorded is the price the TP says it executed at
    bad = []
    for t, m in pairs:
        a, b = _number(t.get("PlatformExecutionPrice")), _number(m.get("Price"))
        digits = _int(m.get("Digits"))
        tol = 0.5 * 10 ** -(digits if digits is not None else 5)
        if a is not None and b is not None and abs(a - b) > tol + 1e-12:
            bad.append({"tp": t.get("ID"), "deal": m.get("Deal"), "symbol": t.get("Symbol"), "side": t.get("Direction"), "tp_price": a, "mt5_price": b})
    out["price_checked"] = sum(1 for t, m in pairs if _number(t.get("PlatformExecutionPrice")) is not None and _number(m.get("Price")) is not None)
    out["price_different"] = len(bad)
    out["price_examples"] = bad[:SAMPLE]

    # 2. the side, and the size in lots (TP volume is in units)
    out["side_different"] = sum(1 for t, m in pairs if _int(m.get("Action")) in (0, 1) and (_int(m.get("Action")) == 0) != (_side(t) == 1))
    size_bad, size_checked = [], 0
    for t, m in pairs:
        vol, size, lots = _number(t.get("Volume")), _number(t.get("ContractSize")), _number(m.get("LotVolume"))
        if vol is None or not size or lots is None:
            continue
        size_checked += 1
        if abs(vol / size - lots) > 1e-6 * max(1.0, lots):
            size_bad.append({"tp": t.get("ID"), "symbol": t.get("Symbol"), "tp_lots": round(vol / size, 6), "mt5_lots": lots})
    out["size_checked"], out["size_different"], out["size_examples"] = size_checked, len(size_bad), size_bad[:SAMPLE]

    # 3. the profit the TP reports for the trader against the profit MT5 booked on the same deals
    books = {}
    big = []
    for t, m in pairs:
        side = books.setdefault(_book(t), {"deals": 0, "tp_profit": 0.0, "mt5_profit": 0.0, "mt5_swap": 0.0, "mt5_commission": 0.0})
        tp_p, m_p = _number(t.get("TraderProfit")) or 0.0, _number(m.get("Profit")) or 0.0
        side["deals"] += 1
        side["tp_profit"] += tp_p
        side["mt5_profit"] += m_p
        side["mt5_swap"] += _number(m.get("Storage")) or 0.0
        side["mt5_commission"] += _number(m.get("Commission")) or 0.0
        if abs(tp_p - m_p) > 0.01:
            big.append((abs(tp_p - m_p), {"tp": t.get("ID"), "deal": m.get("Deal"), "symbol": t.get("Symbol"), "tp_profit": tp_p, "mt5_profit": m_p}))
    out["books"] = {k: {kk: (round(vv, 2) if isinstance(vv, float) else vv) for kk, vv in v.items()} for k, v in books.items()}
    out["profit_different"] = len(big)
    out["profit_examples"] = [x for _, x in sorted(big, key=lambda b: -b[0])[:SAMPLE]]

    # 4. slippage by the page's rule, again by MT5's own price and lots, and the deals that weigh most
    out["slippage"] = {k: v for k, v in slippage(tp_rows, mt5_rows).items() if k in ("a", "b")}       # the page's way: each TP row (leg) on its own price and volume, legs added up per client order
    out["slippage_by_tp"] = {k: v for k, v in slippage(tp_rows).items() if k in ("a", "b")}           # the same again without the MT5 deal list: no order numbers, so every deal is its own order
    detail = []
    slippage(tp_rows, mt5_rows, detail)                                                                 # one entry per TP row (leg), as the page counts them
    out["biggest_slippage"] = sorted(detail, key=lambda x: -abs(x["money"]))[:SAMPLE]
    ids = [_int(t.get("PlatformEntityID")) for t in tp_rows if _int(t.get("PlatformEntityID")) is not None]
    out["tp_rows_sharing_a_deal"] = len(ids) - len(set(ids))                                          # TP rows beyond the first of an MT5 deal: a deal filled in pieces

    # 5. the dollar rate of a pair that ends in USD must be 1
    odd = sorted({(t.get("Symbol"), t.get("UsdPriceConversionRate")) for t in tp_rows if str(t.get("Symbol", "")).upper().endswith("USD")
                  and _number(t.get("UsdPriceConversionRate")) is not None and abs(_number(t["UsdPriceConversionRate"]) - 1.0) > 1e-6}, key=str)
    out["rate_odd"] = [{"symbol": s, "rate": r} for s, r in odd[:SAMPLE]]

    # 6. the clocks: the TP's deal time against MT5's, in hours (a whole number of hours means two clocks, not a fault)
    gaps = [(_epoch(t.get("Time")) - _epoch(m.get("Time"))) / 3600 for t, m in pairs if _epoch(t.get("Time")) is not None and _epoch(m.get("Time")) is not None]
    out["clock_hours"] = round(median(gaps), 2) if gaps else None
    return out
