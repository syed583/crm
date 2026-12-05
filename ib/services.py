"""IB rules: referral attribution, deposit-share and per-lot commissions, payouts into the IB's MT5 account."""

from __future__ import annotations

import time
from decimal import Decimal

from django.db import transaction as db_tx
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction, log
from clients.services import AccountRuleError, staff_post_transaction
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import IBCommission, IBPayout, IBPlan, IBProfile


def apply_for_ib(client: Client, *, website: str = "", notes: str = "", request=None) -> IBProfile:
    ib, created = IBProfile.objects.get_or_create(client=client, defaults={"code": IBProfile.new_code(), "website": website, "notes": notes})
    if created:
        log("ib_applied", actor=client.user, client=client, request=request, detail=ib.code)
    return ib


def approve_ib(ib: IBProfile, *, plan: IBPlan | None, payout_account: TradingAccount | None, actor, request=None) -> IBProfile:
    if payout_account is not None and payout_account.client_id != ib.client_id:
        raise AccountRuleError("The payout account must belong to the IB.")
    ib.status, ib.plan, ib.payout_account = IBProfile.Status.ACTIVE, plan or ib.plan, payout_account or ib.payout_account
    ib.approved_at, ib.approved_by = timezone.now(), actor
    ib.save()
    log("ib_approved", actor=actor, client=ib.client, request=request, detail=f"{ib.code} plan={ib.plan} payout={ib.payout_account}")
    return ib


def attribute_referral(client: Client, code: str) -> IBProfile | None:
    """Link a new client to the IB whose code they registered with (self-referral is ignored)."""
    ib = IBProfile.objects.filter(code=(code or "").strip().upper(), status=IBProfile.Status.ACTIVE).first()
    if ib is None or ib.client_id == client.pk or client.referred_by_id:
        return None
    client.referred_by = ib
    client.save(update_fields=["referred_by"])
    log("referral_attributed", client=client, detail=f"IB {ib.code}")
    return ib


def record_deposit_commission(deposit: Transaction) -> IBCommission | None:
    """A completed deposit by a referred client earns the IB plan's deposit share."""
    ib = deposit.client.referred_by
    if ib is None or ib.status != IBProfile.Status.ACTIVE or ib.plan is None or ib.plan.deposit_percent <= 0:
        return None
    if deposit.type != Transaction.Type.DEPOSIT or deposit.status != Transaction.Status.COMPLETED:
        return None
    ref = f"tx:{deposit.pk}"
    if IBCommission.objects.filter(reference=ref).exists():
        return None
    amount = (deposit.amount * ib.plan.deposit_percent / Decimal("100")).quantize(Decimal("0.01"))
    if amount <= 0:
        return None
    return IBCommission.objects.create(ib=ib, source_client=deposit.client, source_account=deposit.account, kind=IBCommission.Kind.DEPOSIT,
                                       reference=ref, base_amount=deposit.amount, amount=amount)


def scan_lot_commissions(days: int = 2) -> dict:
    """Read closed trades of referred clients' live accounts from MT5 and record per-lot commissions once per deal."""
    out = {"ibs": 0, "accounts": 0, "deals": 0, "commissions": 0, "error": ""}
    now = int(time.time())
    frm = now - days * 86400
    ibs = IBProfile.objects.filter(status=IBProfile.Status.ACTIVE, plan__isnull=False, plan__per_lot__gt=0).select_related("plan")
    try:
        with get_manager_service() as svc:
            for ib in ibs:
                out["ibs"] += 1
                accounts = TradingAccount.objects.filter(client__referred_by=ib, kind=TradingAccount.Kind.LIVE, backend=svc.backend)
                for acc in accounts:
                    out["accounts"] += 1
                    for d in svc.deals(acc.login, frm, now + 86400):
                        if d.action not in (0, 1) or d.entry not in (1, 2, 3) or d.volume_lots <= 0:
                            continue
                        out["deals"] += 1
                        ref = f"deal:{d.ticket}"
                        if IBCommission.objects.filter(reference=ref).exists():
                            continue
                        lots = Decimal(str(round(d.volume_lots, 4)))
                        amount = (lots * ib.plan.per_lot).quantize(Decimal("0.01"))
                        if amount <= 0:
                            continue
                        IBCommission.objects.create(ib=ib, source_client=acc.client, source_account=acc, kind=IBCommission.Kind.LOT,
                                                    reference=ref, lots=lots, amount=amount,
                                                    earned_at=timezone.datetime.fromtimestamp(d.time, tz=timezone.timezone.utc) if d.time else timezone.now())
                        out["commissions"] += 1
    except ManagerServiceError as exc:
        out["error"] = str(exc)
    return out


def pay_out(ib: IBProfile, *, actor=None, request=None) -> IBPayout | None:
    """Deposit all pending commissions into the IB's payout account as one MT5 balance operation."""
    pending = list(ib.commissions.filter(status=IBCommission.Status.PENDING))
    total = sum((c.amount for c in pending), Decimal("0"))
    if not pending or total <= 0:
        return None
    if ib.payout_account is None:
        raise AccountRuleError(f"IB {ib.code} has no payout account set.")
    payout = IBPayout.objects.create(ib=ib, amount=total, account=ib.payout_account, created_by=actor)
    try:
        tx = staff_post_transaction(ib.payout_account, Transaction.Type.IB_COMMISSION, total, method="internal",
                                    reference=f"IB payout {payout.pk}", note=f"{len(pending)} commission(s)", actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        payout.ok, payout.error = False, str(exc)[:255]
        payout.save()
        IBCommission.objects.filter(pk__in=[c.pk for c in pending]).update(status=IBCommission.Status.FAILED, payout=payout)
        log("ib_payout_failed", actor=actor, client=ib.client, request=request, detail=str(exc))
        return payout
    payout.ok, payout.transaction = True, tx
    payout.save()
    IBCommission.objects.filter(pk__in=[c.pk for c in pending]).update(status=IBCommission.Status.PAID, payout=payout)
    log("ib_payout", actor=actor, client=ib.client, account=ib.payout_account, request=request, detail=f"{total} for {len(pending)} commission(s)")
    return payout


def run_commissions(*, days: int = 2, payout: bool = True, actor=None) -> dict:
    """The daily job: scan lots, then pay every IB whose plan has auto payout on."""
    result = scan_lot_commissions(days=days)
    result["payouts"] = []
    if payout:
        for ib in IBProfile.objects.filter(status=IBProfile.Status.ACTIVE, plan__auto_payout=True, payout_account__isnull=False):
            try:
                p = pay_out(ib, actor=actor)
            except AccountRuleError as exc:
                result["payouts"].append((ib.code, f"error: {exc}"))
                continue
            if p is not None:
                result["payouts"].append((ib.code, f"{p.amount} {'ok' if p.ok else 'FAILED ' + p.error}"))
    return result
