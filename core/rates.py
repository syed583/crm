"""The fixed dollar to rupee rate the Owner sets (Settings > Dollar rate). RameePay deposits are made in rupees."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .models import Setting

KEY = "usd_inr_rate"
DEFAULT = Decimal("100")
LOWEST, HIGHEST = Decimal("1"), Decimal("1000")

# one fixed rate for each currency a gateway collects in: how many units for 1 US dollar. No default except INR: the Owner must set it.
CURRENCIES = {
    "INR": {"key": "usd_inr_rate", "name": "Indian rupee", "low": Decimal("1"), "high": Decimal("1000"), "default": Decimal("100")},
    "VND": {"key": "usd_vnd_rate", "name": "Vietnamese dong", "low": Decimal("5000"), "high": Decimal("100000"), "default": None},
    "IDR": {"key": "usd_idr_rate", "name": "Indonesian rupiah", "low": Decimal("5000"), "high": Decimal("100000"), "default": None},
    "MYR": {"key": "usd_myr_rate", "name": "Malaysian ringgit", "low": Decimal("1"), "high": Decimal("20"), "default": None},
}


def parse_rate(text) -> Decimal:
    """A rate with at most 4 decimals, above 0 and not silly. Raises ValueError with a message for the Owner."""
    try:
        rate = Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        raise ValueError("Type the rate as a number, for example 100 or 83.5.") from None
    if not rate.is_finite():
        raise ValueError("Type the rate as a number, for example 100 or 83.5.")
    rate = rate.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if not (LOWEST <= rate <= HIGHEST):
        raise ValueError(f"The rate must be between {LOWEST} and {HIGHEST} rupees for 1 dollar.")
    return rate


def usd_inr_rate() -> Decimal:
    """The rate now in force. A broken stored value falls back to the default rather than breaking deposits."""
    try:
        return parse_rate(Setting.get(KEY) or DEFAULT)
    except ValueError:
        return DEFAULT


def inr_for(usd, rate: Decimal | None = None) -> Decimal:
    """Rupees for a dollar amount, to the paisa: 50 dollars at 100 is 5000.00 rupees."""
    return (Decimal(str(usd)) * (rate if rate is not None else usd_inr_rate())).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def parse_currency_rate(text, currency: str) -> Decimal:
    """Like parse_rate, with the limits that make sense for that currency."""
    cfg = CURRENCIES[currency]
    try:
        rate = Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        raise ValueError("Type the rate as a number, for example 4.45.") from None
    if not rate.is_finite():
        raise ValueError("Type the rate as a number, for example 4.45.")
    rate = rate.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if not (cfg["low"] <= rate <= cfg["high"]):
        raise ValueError(f"The {currency} rate must be between {cfg['low']:f} and {cfg['high']:f} for 1 dollar.")
    return rate


def rate_for(currency: str) -> Decimal | None:
    """The rate in force, or None when the Owner has not set one (and the currency has no default)."""
    cfg = CURRENCIES[currency]
    stored = Setting.get(cfg["key"])
    try:
        return parse_currency_rate(stored, currency) if stored else cfg["default"]
    except ValueError:
        return cfg["default"]


def set_rate(currency: str, new: Decimal, user, note: str = "") -> Decimal | None:
    """Save a rate and write down who changed it. Returns the old rate."""
    from .models import SettingChange
    cfg, old = CURRENCIES[currency], rate_for(currency)
    Setting.set(cfg["key"], str(new))
    SettingChange.objects.create(key=cfg["key"], old_value="" if old is None else str(old), new_value=str(new), note=note[:255], changed_by=user)
    return old


def local_amount(usd, currency: str, rate: Decimal | None = None) -> Decimal:
    """What to collect in the gateway's currency: whole units for dong and rupiah, two decimals for the rest."""
    rate = rate if rate is not None else rate_for(currency)
    exact = Decimal(str(usd)) * rate
    return exact.quantize(Decimal("1") if currency in ("VND", "IDR") else Decimal("0.01"), rounding=ROUND_HALF_UP)
