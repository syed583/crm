"""Tolerant parsing of request values: a bad number never turns into a 500."""


def safe_int(value, default: int = 0, minimum: int | None = None) -> int:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        n = default
    if abs(n) > 2 ** 62:        # bigger than any database number: asking for it would crash the query
        n = default
    if minimum is not None and n < minimum:
        n = minimum
    return n
