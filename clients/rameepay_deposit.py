"""A client's RameePay deposit: the dollar amount becomes a rupee collection order at the Owner's fixed rate.

This step only makes the order and sends the client to RameePay's payment page. It does not credit anything: the deposit stays
pending until the payment is confirmed (by finance, as every deposit is today). Withdrawals and fees are not part of it.
"""

from __future__ import annotations

import secrets

from core.rates import inr_for, usd_inr_rate

from . import rameepay
from .models import RameePayOrder, Transaction, log
from .services import AccountRuleError


def start_order(tx: Transaction, *, return_url: str, actor=None, request=None) -> RameePayOrder:
    """Make the rupee order for a pending RameePay deposit and remember the rate used. A failed order rejects the deposit, so nothing is left waiting."""
    from django.utils import timezone
    existing = RameePayOrder.objects.filter(transaction=tx).first()
    if existing is not None:
        return existing
    if tx.type != Transaction.Type.DEPOSIT or tx.method != Transaction.Method.RAMEEPAY or tx.status != Transaction.Status.PENDING:
        raise AccountRuleError("This is not a pending RameePay deposit.")
    if tx.currency != "USD":
        raise AccountRuleError("RameePay deposits work for USD accounts only.")
    rate = usd_inr_rate()
    inr = inr_for(tx.amount, rate)
    orderid = f"DEP{tx.pk}X{secrets.token_hex(3)}"
    try:
        answer = rameepay.generate_order(inr, orderid, rurl=return_url[:200], note=f"Deposit {tx.pk}")
        url = str(answer.get("url") or "")
        if not url.startswith("https://"):
            raise rameepay.RameePayError("RameePay did not give a payment page.")
    except rameepay.RameePayError as exc:
        tx.status, tx.staff_note, tx.reviewed_at = Transaction.Status.REJECTED, f"RameePay order not made: {exc}"[:255], timezone.now()
        tx.save(update_fields=["status", "staff_note", "reviewed_at"])
        log("rameepay_order_failed", actor=actor, client=tx.client, account=tx.account, request=request, detail=f"#{tx.pk}: {exc}"[:250])
        log("payment_page_failed", actor=actor, client=tx.client, account=tx.account, request=request, detail=f"{tx.amount} {tx.currency}")
        raise AccountRuleError("We could not open the RameePay payment page. Nothing was charged. Please try again or choose another method.") from exc
    order = RameePayOrder.objects.create(transaction=tx, orderid=orderid, usd_amount=tx.amount, rate=rate, inr_amount=inr, payment_url=url, system_id=str(answer.get("orderid") or "")[:60])
    tx.reference, tx.staff_note = orderid, f"RameePay order: {inr} INR at {rate} INR per USD"[:255]
    tx.save(update_fields=["reference", "staff_note"])
    log("rameepay_order_created", actor=actor, client=tx.client, account=tx.account, request=request, detail=f"#{tx.pk}: {tx.amount} USD = {inr} INR at {rate}, order {orderid}")
    return order
