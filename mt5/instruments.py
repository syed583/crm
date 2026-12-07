"""Telling that differently named symbols are the same instrument, and counting their lots on one scale."""

from __future__ import annotations

import re
from datetime import date

_METALS = ("XAU", "XAG", "GC", "SI")
_SIZE_TAG = re.compile(r"[._]?(100G|10G|1G|1KG|10OZ|1OZ)(?=[._A-Z]|$)")
_FUTURE = re.compile(r"^([A-Z]+?)[._]?([FGHJKMNQUVXZ]\d{2})(?!\d)")


FUTURES_CALC_MODES = (1, 33, 34)
_NUMBERED = re.compile(r"^([A-Z]+)_(0[1-9]|1[0-2])(?![0-9A-Z])")


def lot_value(contract: float, calc_mode: int, tick_size: float, tick_value: float) -> float:
    """What one lot is worth per 1.0 of price. Some futures state a contract of 1 while a lot moves 100 or 5000."""
    return tick_value / tick_size if calc_mode in FUTURES_CALC_MODES and tick_size > 0 and tick_value > 0 else contract


_ALIASES = {"DOGUSD": "DOGEUSD", "DASHUSD": "DSHUSD"}     # the same coin spelt two ways
_CRYPTO_I = re.compile(r"USDT?i$")                        # BTCUSDi, DOGEUSDTi


def instrument(symbol: str, today: date | None = None) -> str:
    """EURUSD.b, EURUSD.cnt -> EURUSD; XAUUSD.1kg.b, XAUUSD_10oz.m -> XAUUSD; GC.1kg.G27, GC1ozG27.m, GC_02 -> GCG27."""
    name = (symbol[:-1] if _CRYPTO_I.search(symbol) else symbol).upper()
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
    key = re.split(r"[._]", name)[0]
    if key.endswith("USDT"):
        key = key[:-1]
    return _ALIASES.get(key, key)


def standard_sizes(contracts: dict[str, float]) -> dict[str, float]:
    """One lot of each instrument for counting: its largest contract, ignoring the small-bar (1oz, 1kg ...) symbols.

    The largest is the full-size lot the providers use (100 oz of gold, 100,000 of a currency, 10,000 XRP), so smaller
    contracts count as fractions of it and a lot total is never inflated.
    """
    plain, small = {}, {}
    for name, size in contracts.items():
        upper = name.upper()
        found = small if upper.startswith(_METALS) and _SIZE_TAG.search(upper) else plain
        key = instrument(name)
        found[key] = max(size, found.get(key, 0))
    for key, size in small.items():
        plain.setdefault(key, size)
    return plain


def standard_lots(symbol: str, lots: float, contract: float | None, standard: dict[str, float]) -> float:
    usual = standard.get(instrument(symbol))
    return lots * contract / usual if contract and usual else lots
