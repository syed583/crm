"""Which symbols an account type can trade, read from MT5 and kept for a few hours."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import MT5Group

from .models import openable_mappings

KEEP = timedelta(hours=6)


def symbols_of(group: MT5Group | None) -> list[str]:
    """Names such as XAUUSD.b. If MT5 cannot be asked, the last list read is returned (possibly empty)."""
    if group is None:
        return []
    if group.symbols_at and timezone.now() - group.symbols_at < KEEP:
        return group.symbols
    try:
        with get_manager_service() as svc:
            names = svc.symbol_names(group.name)
    except ManagerServiceError:
        return group.symbols
    group.symbols, group.symbols_at = names, timezone.now()
    MT5Group.objects.filter(pk=group.pk).update(symbols=names, symbols_at=group.symbols_at)
    return names


def symbol_sets(kind: str, staff: bool = False) -> list[dict]:
    """One entry per account type a new account of this kind can be opened in. For staff (every group) the symbol lists
    already stored are used, without asking MT5 for each of the many groups."""
    if staff:
        from .models import staff_openable_mappings
        return [{"value": m.pk, "symbols": m.group.symbols or [], "max": m.product.max_leverage if m.product else None}
                for m in staff_openable_mappings(kind)]
    return [{"value": m.pk, "symbols": symbols_of(m.group)} for m in openable_mappings(kind)]
