from django import template

register = template.Library()


@register.filter
def get_item(d, key):
    try:
        return d.get(key)
    except AttributeError:
        return None


@register.filter
def get_attr(obj, name):
    return getattr(obj, name, "") if obj is not None else ""


@register.filter
def usd0(value):
    """Whole dollars with the sign in front: -119.4 -> "−$119", 1234 -> "$1,234"."""
    from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
    try:
        v = Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return value
    text = f"${abs(v):,.0f}"
    return ("−" + text) if v < 0 else text


@register.filter
def usd2(value):
    """Dollars to the cent with the sign in front: -1234.5 -> "−$1,234.50"."""
    from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
    try:
        v = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return value
    text = f"${abs(v):,.2f}"
    return ("\u2212" + text) if v < 0 else text


@register.filter
def negate(value):
    try:
        return -float(value)
    except (TypeError, ValueError):
        return value


@register.filter
def unixdate(value):
    """A unix time (seconds) as '12 Dec 14:03:55' in UTC."""
    from datetime import datetime, timezone
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).strftime("%d %b %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return value
