"""Keeping investors' money in a PAMM fund apart from the manager's own money.

The fund's money sits in the manager's MT5 account, so every other movement on that account is the manager's:
a withdrawal may only take the manager's own share, and whatever goes in or out changes the manager's units,
so the investors' value per unit does not move.
"""

from __future__ import annotations

from decimal import Decimal

from django.db.models import Sum

from clients.models import Transaction

from .models import PammFund, PammInvestment


def fund_of(account) -> PammFund | None:
    return PammFund.objects.filter(master_account=account, total_units__gt=0).first()


def investor_units(fund: PammFund) -> Decimal:
    return fund.investments.filter(status=PammInvestment.Status.ACTIVE).aggregate(s=Sum("units"))["s"] or Decimal("0")


def manager_value(fund: PammFund, nav: float) -> Decimal:
    own = max(fund.total_units - investor_units(fund), Decimal("0"))
    return (own * Decimal(str(nav))).quantize(Decimal("0.01"))


def _investor_transfer(tx: Transaction, fund: PammFund) -> bool:
    return tx.method == "internal" and tx.reference.startswith((f"PAMM {fund.pk} from", f"PAMM {fund.pk} out"))


def before(tx: Transaction) -> tuple[PammFund, float] | None:
    """Called before money moves on MT5. Returns what `after` needs, or raises when the move would take investors' money."""
    from clients.services import AccountRuleError

    from .services import update_nav
    fund = fund_of(tx.account)
    if fund is None or _investor_transfer(tx, fund):
        return None
    nav = update_nav(fund)
    if nav <= 0 and not investor_units(fund):
        PammFund.objects.filter(pk=fund.pk).update(total_units=0)
        return None
    if nav <= 0:
        raise AccountRuleError("The fund has no value left, so nothing can be moved on this account.")
    if tx.type == Transaction.Type.WITHDRAWAL and investor_units(fund) > 0:
        own = manager_value(fund, nav)
        if tx.amount > own:
            raise AccountRuleError(f"This account holds investors' money. Only your own share, {own:.2f} {tx.currency}, can be taken out.")
    return fund, nav


def after(tx: Transaction, context: tuple[PammFund, float] | None) -> None:
    if context is None:
        return
    fund, nav = context
    fund.refresh_from_db(fields=["total_units"])
    units = (Decimal(str(tx.signed_amount)) / Decimal(str(nav))).quantize(Decimal("0.000001"))
    fund.total_units = max(fund.total_units + units, investor_units(fund))
    fund.save(update_fields=["total_units"])
