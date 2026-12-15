"""What happened on each MT5 account between two dates, read from MT5's own deal records (read only).

Per login: closed P/L (profit, swap, commission and fees of the trade deals in the period), number of closed trades,
deposits and withdrawals (balance entries), credit given and taken back (credit entries), and the spread paid on the trades
(from the market quote MT5 recorded on each deal). Cached for five minutes per
date range, so changing other filters does not read MT5 again.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_DOWN, Decimal

from django.core.cache import cache

from .manager_service import ManagerServiceError, get_manager_service
from .tradecosts import costs_of, formula_check

CACHE_SECONDS = 300
MAX_DAYS = 366
CENT = Decimal("0.01")


def cents(commission: float) -> float:
    """A commission as MT5 books it on the balance: to the cent, for each deal on its own, and a half cent goes toward zero (-0.075 is -0.07, -0.025 is
    -0.02). Found on a real account whose balance was 0.045 more than its exact commissions gave: 8 deals of -0.075 and one of -0.025 are -0.625 exactly,
    -0.58 booked. The rule for a value that is not a half cent (-0.076) is not known from MT5; it is rounded to the nearest cent. Adding the exact
    commissions first and rounding once, as before, left the balance walk a few cents off."""
    return float(Decimal(repr(commission)).quantize(CENT, rounding=ROUND_HALF_DOWN)) + 0.0


def blank() -> dict:
    return {"pl": 0.0, "trades": 0, "deposits": 0.0, "withdrawals": 0.0, "credit_in": 0.0, "credit_out": 0.0,
            "gross": 0.0, "swap": 0.0, "commission": 0.0, "fees": 0.0,
            "lots": 0.0, "a_lots": 0.0,                 # lots traded, and those MT5 recorded a liquidity provider price on (A-book)
            "a_gross": 0.0, "a_swap": 0.0, "a_commission": 0.0,     # of those A-book deals: trade profit, swap, commission with fees
            "a_kept": 0.0,                              # client price against the provider's price, in money (plus = stayed with the broker)
            # spread paid: half of (ask - bid) on each deal. It is inside the price, so already inside "gross": never add it to "pl".
            "spread": 0.0, "a_spread": 0.0, "spread_lots": 0.0,     # all deals, the A-book ones, and the lots it could be worked out for
            "tested": 0, "agreed": 0,                   # closing deals on which that money formula could be checked against MT5's profit
            "a_fees": 0.0,                              # of a_commission, the part that is fees (so commission and fees can be shown apart)
            # every other balance deal (charges, corrections, bonus, dividends ...), counted from the deals themselves and not as a balancing figure
            "other_deals": 0.0, "other_by_action": {},
            "symbols": {}}                              # buy/sell deals, lots and spread for each symbol: {symbol: {deals, lots, spread, a_deals, a_lots, a_spread}}


def _extras(row: dict, d) -> None:
    """Swap, commission or a fee booked on a deposit, withdrawal or credit deal moves the balance too: it is "other", not part of the deposit."""
    extra = d.swap + cents(d.commission) + d.fee
    if extra:
        row["other_deals"] += extra
        row["other_by_action"][d.action] = row["other_by_action"].get(d.action, 0.0) + extra


def _figures_from(deals, to: int) -> dict[int, dict]:
    """The figures of each account from deals already read, up to the time `to`. The sums are exactly those of figures()."""
    out: dict[int, dict] = defaultdict(blank)
    for d in deals:
        if d.time > to:
            continue
        row = out[d.login]
        if d.action in (0, 1):                                    # buy / sell
            row["pl"] += d.profit + d.swap + cents(d.commission) + d.fee
            row["gross"] += d.profit                               # the pieces of "pl": trade profit, swap, commission, fees
            row["swap"] += d.swap
            row["commission"] += cents(d.commission)
            row["fees"] += d.fee
            row["lots"] += d.volume_lots
            costs = costs_of(d)                                    # None when MT5 gave no quote with the deal
            spread = (costs or {}).get("spread_usd")
            sym = row["symbols"].setdefault(d.symbol, {"deals": 0, "lots": 0.0, "spread": 0.0, "a_deals": 0, "a_lots": 0.0, "a_spread": 0.0})
            sym["deals"] += 1
            sym["lots"] += d.volume_lots
            if spread is not None:
                row["spread"] += spread
                row["spread_lots"] += d.volume_lots
                row["a_spread"] += spread if d.price_gateway > 0 else 0.0
                sym["spread"] += spread
                sym["a_spread"] += spread if d.price_gateway > 0 else 0.0
            if d.price_gateway > 0:
                sym["a_deals"] += 1
                sym["a_lots"] += d.volume_lots
                row["a_fees"] += d.fee
                row["a_lots"] += d.volume_lots
                row["a_gross"] += d.profit
                row["a_swap"] += d.swap
                row["a_commission"] += cents(d.commission) + d.fee
                row["a_kept"] += (costs or {}).get("lp_usd") or 0.0
            ok = formula_check(d)
            if ok is not None:
                row["tested"] += 1
                row["agreed"] += 1 if ok else 0
            if d.entry in (1, 2, 3):                               # a deal that closes a position
                row["trades"] += 1
        elif d.action == 2:                                        # balance: deposit or withdrawal
            if d.profit >= 0:
                row["deposits"] += d.profit
            else:
                row["withdrawals"] += -d.profit
            _extras(row, d)
        elif d.action == 3:                                        # credit given or taken back
            if d.profit >= 0:
                row["credit_in"] += d.profit
            else:
                row["credit_out"] += -d.profit
            _extras(row, d)
        elif d.action not in CREDIT_ACTIONS:                       # charge, correction, bonus, dividend, tax ...: moves the balance, is neither trade nor deposit
            amount = d.profit + d.swap + cents(d.commission) + d.fee
            row["other_deals"] += amount
            row["other_by_action"][d.action] = row["other_by_action"].get(d.action, 0.0) + amount
    out = {login: {k: (round(v, 2) if isinstance(v, float) else v) for k, v in row.items()} for login, row in out.items()}
    for row in out.values():
        row["other_by_action"] = {a: round(v, 2) for a, v in row["other_by_action"].items()}
        for s in row["symbols"].values():
            for k in ("lots", "spread", "a_lots", "a_spread"):
                s[k] = round(s[k], 4 if k.endswith("lots") else 2)
    return out


def figures(start: date, end: date, until: int | None = None) -> tuple[dict[int, dict], str]:
    """({login: figures}, error text). The days are whole days, start to end inclusive. `until` (a time on MT5's clock) cuts the
    period off at the moment the balances were read, so that the figures and the balances describe the same moment: without it, a
    period that ends today counted deals a few minutes earlier or later than the balance did, and the difference landed in the
    balancing 'Other' line of the balance bridge."""
    frm = calendar.timegm(datetime.combine(start, time.min, tzinfo=timezone.utc).utctimetuple())
    to = calendar.timegm(datetime.combine(end, time.max, tzinfo=timezone.utc).utctimetuple())
    cut = until is not None and until < to
    if cut:
        to = until
    key = f"mt5.period.{start.isoformat()}.{end.isoformat()}" + (f".{to}" if cut else "")
    cached = cache.get(key)
    if cached is not None:
        return cached, ""
    try:
        with get_manager_service() as svc:
            deals = svc.deals_in_group("*", frm, to, strict=True)
    except ManagerServiceError as exc:
        return {}, str(exc)
    out = _figures_from(deals, to)
    cache.set(key, out, 60 if cut else CACHE_SECONDS)       # a period that runs up to now is read again after a minute
    return out, ""


def balance_statement(balance_now: float, registration, after_end: float, after_open: float, figures_: dict, day_start, day_end):
    """One account's balance as a statement for some days: (opening, closing, other), where opening + deposits - withdrawals + closed P/L +
    other = closing. after_end and after_open are how much the balance moved after the last day and after the day before the first one
    (changes_after). None for an account opened after the last day; an account opened during the days started at 0."""
    if registration and registration > day_end:
        return None
    closing = round((balance_now or 0) - after_end, 2)
    opening = 0.0 if (registration and registration >= day_start) else round((balance_now or 0) - after_open, 2)
    other = round(closing - opening - figures_["deposits"] + figures_["withdrawals"] - figures_["pl"], 2)   # charges, corrections, bonus ...
    return opening, closing, other


CREDIT_ACTIONS = (3, 20)       # credit given or taken back, and stop-out compensation paid as credit


def _changes_from(deals, until: int) -> dict[int, dict]:
    """How much each account's balance and credit moved, from deals already read, up to the time `until`. Exactly the sums of changes_after()."""
    out: dict[int, dict] = defaultdict(lambda: {"balance": 0.0, "credit": 0.0})
    for d in deals:
        if d.time > until:
            continue
        if d.action in CREDIT_ACTIONS:
            out[d.login]["credit"] += d.profit
        else:
            out[d.login]["balance"] += d.profit + d.swap + cents(d.commission) + d.fee
    return {login: {k: round(v, 2) for k, v in row.items()} for login, row in out.items()}


def changes_after(end: date, until: int | None = None) -> tuple[dict[int, dict], str]:
    """({login: {"balance": change, "credit": change}}, error text) for everything MT5 booked after the close of `end` up to
    `until` (a time on the MT5 server's clock: the moment the balances were read). A balance on that day is the balance read at
    `until` minus this change. Every deal moves the balance (trades with their swap, commission and fees, deposits,
    withdrawals, charges, corrections, ...) except the credit ones, which move the credit.

    Days, like deal times, are on the MT5 server's clock (its midnight, the same day as MT5's own reports)."""
    frm = calendar.timegm(datetime.combine(end, time.max, tzinfo=timezone.utc).utctimetuple()) + 1
    key = f"mt5.after.{end.isoformat()}.{until}"
    cached = cache.get(key) if until is not None else None    # cached only for a fixed moment, never for "now"
    if cached is not None:
        return cached, ""
    try:
        with get_manager_service() as svc:
            if until is None:
                until = svc.server_time()
            if until < frm:                                  # that day has not closed yet: nothing after it
                return {}, ""
            deals = svc.deals_in_group("*", frm, until + 1, strict=True)
    except ManagerServiceError as exc:
        return {}, str(exc)
    out = _changes_from(deals, until)
    if key.endswith(".None") is False:
        cache.set(key, out, CACHE_SECONDS)
    return out, ""


def read_period(start: date, end: date, until: int | None):
    """(figures, after_end, after_open, error): what figures(start, end, until) and changes_after() for the last day and for the day before the
    first day give, from ONE read of the deals (start to `until`) instead of three, and one connection to MT5. All three lie inside that one
    window, and the sums are the same functions the three calls use, so the numbers are identical. Each answer is also put in the cache under
    the key the single calls use, so they are found there afterwards. A period that runs up to now is kept for a minute, a closed one for five."""
    frm = calendar.timegm(datetime.combine(start, time.min, tzinfo=timezone.utc).utctimetuple())
    end_eod = calendar.timegm(datetime.combine(end, time.max, tzinfo=timezone.utc).utctimetuple())
    cut = until is not None and until < end_eod
    to = until if cut else end_eod
    until_given = until is not None
    key_fig = f"mt5.period.{start.isoformat()}.{end.isoformat()}" + (f".{to}" if cut else "")
    key_end, key_open = (f"mt5.after.{d.isoformat()}.{until}" for d in (end, start - timedelta(days=1)))
    found = tuple(cache.get(k) if until is not None else None for k in (key_fig, key_end, key_open))
    if all(f is not None for f in found):
        return found[0], found[1], found[2], ""
    try:
        with get_manager_service() as svc:
            if until is None:
                until = svc.server_time()
            deals = svc.deals_in_group("*", frm, until + 1, strict=True)
    except ManagerServiceError as exc:
        return {}, {}, {}, str(exc)
    figs = _figures_from([d for d in deals if d.time <= to], to)
    after_end = _changes_from([d for d in deals if d.time >= end_eod + 1], until) if until >= end_eod + 1 else {}
    after_open = _changes_from([d for d in deals if d.time >= frm], until) if until >= frm else {}
    ttl = 60 if cut else CACHE_SECONDS
    cache.set(key_fig, figs, ttl)
    if until_given:                                          # without a fixed moment the balance changes are not kept, as in changes_after()
        cache.set(key_end, after_end, ttl)
        cache.set(key_open, after_open, ttl)
    return figs, after_end, after_open, ""
