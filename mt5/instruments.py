"""Telling that differently named symbols are the same instrument, and counting their lots on one scale."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date

_METALS = ("XAU", "XAG", "GC", "SI")
_SIZE_TAG = re.compile(r"[._]?(100G|10G|1G|1KG|10OZ|1OZ)(?=[._A-Z]|$)")
_FUTURE = re.compile(r"^([A-Z]+?)[._]?([FGHJKMNQUVXZ]\d{2})(?!\d)")


FUTURES_CALC_MODES = (1, 33, 34)
_NUMBERED = re.compile(r"^([A-Z]+)_(0[1-9]|1[0-2])(?![0-9A-Z])")


def lot_value(contract: float, calc_mode: int, tick_size: float, tick_value: float) -> float:
    """What one lot is worth per 1.0 of price. Some futures state a contract of 1 while a lot moves 100 or 5000."""
    return tick_value / tick_size if calc_mode in FUTURES_CALC_MODES and tick_size > 0 and tick_value > 0 else contract


def instrument(symbol: str, today: date | None = None) -> str:
    """EURUSD.b, EURUSD.cnt -> EURUSD; XAUUSD.1kg.b, XAUUSD_10oz.m -> XAUUSD; GC.1kg.G27, GC1ozG27.m, GC_02 -> GCG27."""
    name = symbol.upper()
    numbered = _NUMBERED.match(name)
    if numbered:      # month written as a number: the contract expiring in that month, this year or next
        today, month = today or date.today(), int(numbered.group(2))
        year = today.year if month >= today.month - 1 else today.year + 1
        return f"{numbered.group(1)}{'FGHJKMNQUVXZ'[month - 1]}{year % 100:02d}"
    if name.startswith(_METALS):
        name = _SIZE_TAG.sub("", name)
    future = _FUTURE.match(name)
    if future:
        return future.group(1) + future.group(2)
    return re.split(r"[._]", name)[0]


def standard_sizes(contracts: dict[str, float]) -> dict[str, float]:
    """The usual contract size of each instrument: the commonest one, ignoring the small-bar (1oz, 1kg ...) symbols."""
    plain, small = defaultdict(Counter), defaultdict(Counter)
    for name, size in contracts.items():
        upper = name.upper()
        tagged = upper.startswith(_METALS) and bool(_SIZE_TAG.search(upper))
        (small if tagged else plain)[instrument(name)][size] += 1
    out = {key: max(c.items(), key=lambda kv: (kv[1], kv[0]))[0] for key, c in plain.items()}
    for key, c in small.items():
        out.setdefault(key, max(c))
    return out


def standard_lots(symbol: str, lots: float, contract: float | None, standard: dict[str, float]) -> float:
    usual = standard.get(instrument(symbol))
    return lots * contract / usual if contract and usual else lots
