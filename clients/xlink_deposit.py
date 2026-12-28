"""A client's X-Link deposit: the dollar amount becomes an amount in the shop's currency at the Owner's fixed rate, and X-Link makes a payment link.

Like the RameePay deposit, this step only makes the link and sends the client to pay. Nothing is credited here: the deposit stays pending until it is confirmed.
"""

from __future__ import annotations

import secrets

from django.utils import timezone

from core.rates import local_amount, rate_for

from . import xlink
from .models import Transaction, XLinkOrder, log
from .services import AccountRuleError

METHOD_CURRENCY = {"xlink_vnd": "VND", "xlink_idr": "IDR", "xlink_myr": "MYR"}
# what X-Link asks the payer for, by currency (field in the deposit form -> name X-Link wants)
DETAILS = {
    "VND": {"pay_bank_code": "bank_code", "pay_account_number": "account_number", "pay_account_name": "account_name"},
    "IDR": {"pay_bank_code": "bank_code", "pay_email": "customer_email", "pay_account_name": "account_name", "pay_phone": "customer_phone"},
    "MYR": {},
}


def start_order(tx: Transaction, details: dict, *, return_url: str = "", callback_url: str = "", actor=None, request=None) -> XLinkOrder:
    """Make the payment link for a pending X-Link deposit. A failed link rejects the deposit, so nothing is left waiting."""
    existing = XLinkOrder.objects.filter(transaction=tx).first()
    if existing is not None:
        return existing
    currency = METHOD_CURRENCY.get(tx.method, "")
    if not currency or tx.type != Transaction.Type.DEPOSIT or tx.status != Transaction.Status.PENDING:
        raise AccountRuleError("This is not a pending X-Link deposit.")
    if tx.currency != "USD":
        raise AccountRuleError("X-Link deposits work for USD accounts only.")
    rate = rate_for(currency)
    if rate is None:
        raise AccountRuleError("This payment method is not available yet.")
    local = local_amount(tx.amount, currency, rate)
    number = f"DEP{tx.pk}X{secrets.token_hex(3)}"
    metadata = {name: str(details.get(field, "")).strip() for field, name in DETAILS[currency].items()}
    try:
        made = xlink.create_payment_link(currency, amount=format(local, "f"), operation_number=number, payer_id=f"client{tx.client_id}",
                                         metadata=metadata or None, callback_url=callback_url, return_url=return_url)
    except xlink.XLinkError as exc:
        tx.status, tx.staff_note, tx.reviewed_at = Transaction.Status.REJECTED, f"X-Link link not made: {exc}"[:255], timezone.now()
        tx.save(update_fields=["status", "staff_note", "reviewed_at"])
        log("xlink_order_failed", actor=actor, client=tx.client, account=tx.account, request=request, detail=f"#{tx.pk}: {exc}"[:250])
        log("payment_page_failed", actor=actor, client=tx.client, account=tx.account, request=request, detail=f"{tx.amount} {tx.currency}")
        raise AccountRuleError("We could not open the payment page. Nothing was charged. Please try again or choose another method.") from exc
    order = XLinkOrder.objects.create(transaction=tx, currency=currency, operation_number=number, usd_amount=tx.amount, rate=rate, local_amount=local,
                                      payment_url=made["url"][:800], system_id=made["id"])
    tx.reference, tx.staff_note = number, f"X-Link order: {local:,.2f} {currency} at {rate} {currency} per USD"[:255]
    tx.save(update_fields=["reference", "staff_note"])
    log("xlink_order_created", actor=actor, client=tx.client, account=tx.account, request=request, detail=f"#{tx.pk}: {tx.amount} USD = {local} {currency} at {rate}, order {number}")
    return order
