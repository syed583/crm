"""The fixed dollar to rupee rate the Owner sets (Settings > Dollar rate). RameePay deposits are made in rupees."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .models import Setting

KEY = "usd_inr_rate"
DEFAULT = Decimal("100")
LOWEST, HIGHEST = Decimal("1"), Decimal("1000")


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
