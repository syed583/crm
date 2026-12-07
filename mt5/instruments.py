"""Telling that differently named symbols are the same instrument, and counting their lots on one scale."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

_METALS = ("XAU", "XAG", "GC", "SI")
_SIZE_TAG = re.compile(r"[._]?(100G|10G|1G|1KG|10OZ|1OZ)(?=[._A-Z]|$)")
_FUTURE = re.compile(r"^([A-Z]+?)[._]?([FGHJKMNQUVXZ]\d{2})(?!\d)")


def instrument(symbol: str) -> str:
    """EURUSD.b, EURUSD.cnt -> EURUSD; XAUUSD.1kg.b, XAUUSD_10oz.m -> XAUUSD; GC.1kg.G27, GC1ozG27.m -> GCG27."""
    name = symbol.upper()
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
