"""The arithmetic of a partner settlement: one trading result divided between the partner, the liquidity provider and the broker.

Every amount is in USD and signed from the partner's side: plus when their side won, minus when it lost. The partner's share is their own part of
it; the A-book part is settled with the liquidity provider (LP) and the B-book part with the broker's own pocket. The three always add up to the
result, to the cent. Nothing here reads MT5 or the database.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .services import AccountRuleError

CENT = Decimal("0.01")
MOST = Decimal("999999999999.99")          # what the database columns hold, with room to spare


def number(text, what: str, *, places: Decimal = CENT) -> Decimal:
    """A typed number such as "-20,000.50". Refuses anything else, naming the box."""
    try:
        value = Decimal(str(text).strip().replace(",", "").replace("%", "")).quantize(places, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise AccountRuleError(f"{what}: write a number.")
    if not value.is_finite() or abs(value) > MOST:
        raise AccountRuleError(f"{what}: that number is too large.")
    return value + 0                        # "-0.00" becomes "0.00"


def shares(partner, a_book, b_book) -> tuple[Decimal, Decimal, Decimal]:
    """The three percentages, each from 0 to 100, adding up to exactly 100."""
    values = []
    for text, what in ((partner, "Partner share %"), (a_book, "A-book %"), (b_book, "B-book %")):
        value = number(text, what)
        if not 0 <= value <= 100:
            raise AccountRuleError(f"{what}: a percentage is from 0 to 100.")
        values.append(value)
    if sum(values) != 100:
        raise AccountRuleError(f"Partner share + A-book + B-book must be 100%. It is {sum(values).normalize():f}% now.")
    return tuple(values)


def divide(result: Decimal, c_pct: Decimal, a_pct: Decimal, b_pct: Decimal) -> dict:
    """{"partner", "a", "b"}: the result's three parts. A cent lost to rounding goes to the last part that has a percentage."""
    wanted = (("partner", c_pct), ("a", a_pct), ("b", b_pct))
    last = [key for key, pct in wanted if pct][-1]
    out = {key: (result * pct / 100).quantize(CENT, rounding=ROUND_HALF_UP) + 0 for key, pct in wanted}
    out[last] = result - sum(v for key, v in out.items() if key != last) + 0
    return out


def checked(result: Decimal, parts: dict, pcts: tuple) -> bool:
    """Do the three parts add up to the result, each within a cent of its percentage?"""
    return (sum(parts.values()) == result
            and all(abs(parts[key] - result * pct / 100) <= CENT for key, pct in zip(("partner", "a", "b"), pcts)))


def labels(parts: dict) -> dict:
    """What each amount means, and what moves between the partner and the broker."""
    between = parts["a"] + parts["b"]           # the partner keeps their own share, so only the rest changes hands
    return {
        "a": "receive from LP" if parts["a"] > 0 else "pay LP" if parts["a"] < 0 else "nothing with LP",
        "b": "comes out of our pocket" if parts["b"] > 0 else "goes into our pocket" if parts["b"] < 0 else "nothing for us",
        "partner": "partner's part of the win" if parts["partner"] > 0 else "partner's part of the loss, not paid" if parts["partner"] < 0 else "nothing",
        "settle": "We pay the partner" if between > 0 else "Partner pays us" if between < 0 else "Nothing changes hands",
        "settle_amount": abs(between),
    }


def in_inr(amount: Decimal, rate: Decimal | None) -> Decimal | None:
    """For display only: the USD amount at the run's rate."""
    return None if rate is None else (amount * rate).quantize(CENT, rounding=ROUND_HALF_UP) + 0
