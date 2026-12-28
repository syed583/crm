"""Automatic crediting when a payment gateway reports that money arrived.

The client asks for a deposit in the CRM, which gives it the reference DEP-<number>. The gateway then calls
/api/payments/notify/ with JSON {"payment_id", "reference", "amount", "currency", "status": "paid"} and the header
X-Signature = HMAC-SHA256 of the exact body with PAYMENT_WEBHOOK_SECRET (hex). Only a pending deposit with the same
amount and currency is credited, and each payment only once. Without the secret in .env the address does not exist.
Each gateway signs in its own way, so this is adapted to the one chosen before real use.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.http import Http404, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from mt5.manager_service import ManagerServiceError

from .models import GatewayPayment, Transaction, log
from .services import AccountRuleError, execute_transaction


def secret() -> str:
    return os.environ.get("PAYMENT_WEBHOOK_SECRET", "").strip()


def _answer(status: int, result: str):
    return JsonResponse({"result": result}, status=status)


@csrf_exempt
@require_POST
def gateway_notify(request):
    key = secret()
    if not key:
        raise Http404
    body = request.body
    expected = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
    if len(body) > 10_000 or not hmac.compare_digest(expected.encode(), request.headers.get("X-Signature", "").encode()):
        return _answer(403, "bad signature")
    try:
        data = json.loads(body)
        payment_id, reference = str(data["payment_id"])[:100], str(data["reference"])
        amount, currency = Decimal(str(data["amount"])).quantize(Decimal("0.01")), str(data["currency"]).upper()
    except (ValueError, KeyError, TypeError, InvalidOperation):
        return _answer(400, "bad message")
    if data.get("status") != "paid" or not payment_id:
        return _answer(200, "ignored: not paid")
    match = re.fullmatch(r"DEP-(\d{1,12})", reference)
    tx = Transaction.objects.filter(pk=int(match.group(1)), type=Transaction.Type.DEPOSIT).select_related("account", "client").first() if match else None
    try:
        with transaction.atomic():
            payment = GatewayPayment.objects.create(payment_id=payment_id, transaction=tx, amount=amount, currency=currency[:8])
    except IntegrityError:
        return _answer(200, "already received")
    problem = ("no deposit request has this reference" if tx is None else
               f"the request is already {tx.status}" if tx.status != Transaction.Status.PENDING else
               f"amount or currency differs from the request ({tx.amount} {tx.currency})" if (tx.amount, tx.currency) != (amount, currency) else "")
    if not problem:
        try:
            execute_transaction(tx, actor=None, note=f"Paid by gateway, payment {payment_id}"[:255])
        except (ManagerServiceError, AccountRuleError) as exc:
            problem = f"MT5 did not accept it: {exc}"
            # back to "waiting" so the team can credit it by hand, but never when the team has just completed it themselves
            Transaction.objects.filter(pk=tx.pk).exclude(status=Transaction.Status.COMPLETED).update(
                status=Transaction.Status.PENDING, staff_note=f"PAID at gateway ({payment_id}), credit by hand: {exc}"[:255])
    payment.credited, payment.problem = not problem, problem[:255]
    payment.save(update_fields=["credited", "problem"])
    log("gateway_payment" if not problem else "gateway_payment_held", client=tx.client if tx else None,
        account=tx.account if tx else None, detail=f"{payment_id} {amount} {currency} {problem}"[:255])
    return _answer(200, "credited" if not problem else "received, waiting for staff")
