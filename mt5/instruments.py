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


_FUTURE_DIGIT_ROOT = re.compile(r"^([A-Z]+\d+)[._]([FGHJKMNQUVXZ]\d{2})(?!\d)")      # NIY225.Z26, FTSE100.Z26
_YEAR_FIRST = re.compile(r"^([A-Z]{2,})(\d{2})([FGHJKMNQUVXZ])(?![A-Z0-9])")
_EXCHANGE_CODES = ("US", "AMS", "DE", "FR", "UK", "NL", "HK", "JP", "CH", "IT", "ES")
OVERRIDES: dict[str, str] = {}      # symbol name -> instrument, as the owner corrected it on Symbol mapping


def instrument(symbol: str, today: date | None = None) -> str:
    """EURUSD.b, EURUSD.cnt -> EURUSD; XAUUSD.1kg.b, XAUUSD_10oz.m -> XAUUSD; GC.1kg.G27, GC1ozG27.m, GC_02 -> GCG27."""
    if symbol in OVERRIDES:
        return OVERRIDES[symbol]
    name = (symbol[:-1] if _CRYPTO_I.search(symbol) else symbol).upper()
    numbered = _NUMBERED.match(name)
    if numbered:      # month written as a number: the contract expiring in that month, this year or next
        today, month = today or date.today(), int(numbered.group(2))
        year = today.year if month >= today.month - 1 else today.year + 1
        return f"{numbered.group(1)}{'FGHJKMNQUVXZ'[month - 1]}{year % 100:02d}"
    if name.startswith(_METALS):
        name = _SIZE_TAG.sub("", name)
    future = _FUTURE.match(name) or _FUTURE_DIGIT_ROOT.match(name)
    if future:
        return future.group(1) + future.group(2)
    year_first = _YEAR_FIRST.match(name)       # SI26Z is the same contract as SIZ26
    if year_first:
        return year_first.group(1) + year_first.group(3) + year_first.group(2)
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


def match_to(symbol: str, ours) -> str:
    """The instrument of an LP's symbol, using our name for it. Some LPs add the exchange to a share: AAPUS.b is AAP."""
    key = instrument(symbol)
    if key in ours:
        return key
    for code in _EXCHANGE_CODES:
        if key.endswith(code) and len(key) > len(code) and key[:-len(code)] in ours:
            return key[:-len(code)]
    return key


def standard_lots(symbol: str, lots: float, contract: float | None, standard: dict[str, float]) -> float:
    usual = standard.get(instrument(symbol))
    return lots * contract / usual if contract and usual else lots


CATEGORIES = [("forex", "Forex"), ("gold", "Gold"), ("silver", "Silver"), ("indices", "Indices"), ("energy", "Oil & gas"), ("crypto", "Crypto"), ("other", "Other")]
_CURRENCIES = set("USD EUR GBP JPY CHF AUD NZD CAD SGD HKD SEK NOK DKK ZAR MXN TRY CNH PLN HUF CZK INR AED SAR THB".split())
_OTHER_METALS = {"XPTUSD", "XPDUSD", "CUCUSD"}
_MONTH = r"(?:[FGHJKMNQUVXZ]\d{2})?"
_GOLD = re.compile(r"^(XAU[A-Z]{3}\d*|GC" + _MONTH + r")$")
_SILVER = re.compile(r"^(XAG[A-Z]{3}|SI" + _MONTH + r")$")
_ENERGY = re.compile(r"^(XTIUSD|XBRUSD|XNGUSD|WTIUSD|BRNUSD|UKOUSD|USOUSD|NGCUSD|WTI|BRENT|USOIL|UKOIL|CL" + _MONTH + r"|NG" + _MONTH + r")$")
_INDEX = re.compile(r"^(DJIUSD|NDXUSD|RSLUSD|U30USD|XINUSD|US30|US500|US100|NAS100|NASUSD|SPX500|S&P500|DAX40|GER40|UK100|100GBP|JPN225|225JPN|HK50|AUS200|FRA40|EU50|AEX25|NQ" + _MONTH
                    + r"|ES" + _MONTH + r"|YM" + _MONTH + r"|G?NIFTY\w*)$")


def category(symbol: str) -> str:
    """The family a symbol belongs to, for rebate rates."""
    key = instrument(symbol)
    if _GOLD.match(key):
        return "gold"
    if _SILVER.match(key):
        return "silver"
    if _ENERGY.match(key):
        return "energy"
    if _INDEX.match(key):
        return "indices"
    if len(key) == 6 and key[:3] in _CURRENCIES and key[3:] in _CURRENCIES:
        return "forex"
    if key.endswith("USD") and len(key) >= 6 and key not in _OTHER_METALS:      # what is left priced in USD is a coin
        return "crypto"
    return "other"


def rebate_lots(symbol: str, lots: float, contract: float | None, standard: dict[str, float]) -> float:
    """Lots a rebate is paid on: forex and metals are counted in standard lots, so cent and mini contracts earn less."""
    if category(symbol) in ("forex", "gold", "silver"):
        return standard_lots(symbol, lots, contract, standard)
    return lots / 100 if symbol.lower().endswith(".cnt") else lots
