"""Live accounts get their MT5 number from their own series, so the number alone shows whether an account is live or demo.

CRM_MT5_LIVE_LOGIN_FROM and CRM_MT5_LIVE_LOGIN_TO in .env set the series (for example 8000000 and 8999999). When both are
set, a new LIVE account is created with the next number of the series that is free both in the CRM and on the MT5 server
(read first). Demo accounts are not changed: MT5 gives them a number from its own automatic range, as before.
If the two settings are empty or wrong, nothing changes: MT5 numbers every account by itself.

Two things are reported to the Owner (audit log and the notification bell), never hidden:
  * MT5 created a live account but gave it another number than the one asked for;
  * MT5 gave a demo account a number inside the live series (its automatic range has reached the live series).
"""

from __future__ import annotations

from django.conf import settings

from mt5.manager_service import AccountCreated, ManagerServiceError

MAX_CHECKS = 200          # numbers looked at on the MT5 server before giving up (each look is one read)


class SeriesFull(ManagerServiceError):
    pass


def live_series() -> tuple[int, int] | None:
    """(first, last) of the live series, or None when it is not set (or not set correctly)."""
    first = str(getattr(settings, "CRM_MT5_LIVE_LOGIN_FROM", "") or "").strip()
    last = str(getattr(settings, "CRM_MT5_LIVE_LOGIN_TO", "") or "").strip()
    if not (first.isdigit() and last.isdigit()):
        return None
    first, last = int(first), int(last)
    return (first, last) if 0 < first <= last else None


def in_live_series(login: int) -> bool:
    series = live_series()
    return bool(series) and series[0] <= int(login) <= series[1]


def _candidates(series: tuple[int, int]):
    """Numbers of the series in order, starting after the highest live number the CRM already gave; numbers the CRM knows are skipped."""
    from .models import TradingAccount
    first, last = series
    in_range = TradingAccount.objects.filter(login__gte=first, login__lte=last)
    used = set(in_range.values_list("login", flat=True))
    live = list(in_range.filter(kind=TradingAccount.Kind.LIVE).values_list("login", flat=True))
    start = min(max(live) + 1, last) if live else first     # carry on after the last live number; any other number in range is skipped
    for n in list(range(start, last + 1)) + list(range(first, min(start, last + 1))):
        if n not in used:
            yield n


def create_live(svc, series: tuple[int, int], **details) -> AccountCreated:
    """Create a live account with the next free number of the series. Raises SeriesFull when no free number is found."""
    checks = 0
    for n in _candidates(series):
        if checks >= MAX_CHECKS:
            break
        checks += 1
        if svc.user_info(n) is not None:          # already on the server (for example opened by hand in MT5 Manager)
            continue
        try:
            return svc.create_account(login=n, **details)
        except ManagerServiceError:
            if svc.user_info(n) is not None:       # taken in the meantime: try the next number
                continue
            raise
    raise SeriesFull(f"No free number found in the live series {series[0]}-{series[1]} after {checks} checks. "
                     "Ask the Owner to widen CRM_MT5_LIVE_LOGIN_FROM / CRM_MT5_LIVE_LOGIN_TO.")
