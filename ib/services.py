"""IB rules: referral attribution, deposit-share and per-lot commissions, payouts into the IB's MT5 account."""

from __future__ import annotations

import time
from decimal import Decimal

from django.db import models, transaction as db_tx
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction, log
from clients.services import AccountRuleError, staff_post_transaction
from mt5.instruments import rebate_lots, standard_sizes
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import IBCommission, IBPayout, IBPlan, IBProfile, IBProof, IBSpreadOption

MAX_PROOFS = 8


def _overrides(commission: IBCommission) -> list[IBCommission]:
    """Level-2 and level-3 shares: the IB who referred this IB earns level2_percent of the commission, and so on one level up."""
    out, child, level = [], commission.ib, 2
    while level <= 3:
        parent = child.parent
        if parent is None or parent.plan is None:
            break
        pct = parent.plan.level2_percent if level == 2 else parent.plan.level3_percent
        ref = f"{commission.reference}:L{level}:{parent.pk}"
        if pct > 0 and not IBCommission.objects.filter(reference=ref).exists():
            amount = (commission.amount * pct / Decimal("100")).quantize(Decimal("0.01"))
            if amount > 0:
                out.append(IBCommission.objects.create(ib=parent, source_client=commission.source_client, source_account=commission.source_account,
                                                       kind=IBCommission.Kind.OVERRIDE, reference=ref, lots=commission.lots, base_amount=commission.amount,
                                                       amount=amount, level=level, symbol=commission.symbol, source_commission=commission,
                                                       earned_at=commission.earned_at))
        child, level = parent, level + 1
    return out


def _maybe_cpa(client: Client, ib: IBProfile) -> IBCommission | None:
    """One-off CPA once a referred client's completed deposits reach the plan's minimum."""
    plan = ib.plan
    if plan is None or plan.cpa_amount <= 0:
        return None
    ref = f"cpa:{client.pk}"
    if IBCommission.objects.filter(reference=ref).exists():
        return None
    from django.db.models import Sum
    total = (client.transactions.filter(type=Transaction.Type.DEPOSIT, status=Transaction.Status.COMPLETED)
             .exclude(method=Transaction.Method.INTERNAL).aggregate(s=Sum("amount"))["s"] or Decimal("0"))
    if total < plan.cpa_min_deposit:
        return None
    c = IBCommission.objects.create(ib=ib, source_client=client, kind=IBCommission.Kind.CPA, reference=ref, base_amount=total, amount=plan.cpa_amount)
    _overrides(c)
    return c


def request_payout(ib: IBProfile, *, request=None) -> IBProfile:
    ib.payout_requested_at = timezone.now()
    ib.save(update_fields=["payout_requested_at"])
    log("ib_payout_requested", actor=ib.client.user, client=ib.client, request=request, detail=f"{ib.code}: {ib.pending_total()} pending")
    return ib


def add_proofs(ib: IBProfile, files, *, request=None) -> int:
    """Store checked proof files. Re-opens an application that was not accepted."""
    from django.core.exceptions import ValidationError
    from core.uploads import check_upload
    files = list(files)
    if ib.proofs.count() + len(files) > MAX_PROOFS:
        raise AccountRuleError(f"At most {MAX_PROOFS} files can be added.")
    try:
        for f in files:
            check_upload(f)
    except ValidationError as exc:
        raise AccountRuleError(f"{f.name}: {exc.messages[0]}") from exc
    for f in files:
        IBProof.objects.create(ib=ib, file=f, original_name=f.name[:255])
    if files:
        if ib.status == IBProfile.Status.REJECTED:
            ib.status, ib.reject_reason = IBProfile.Status.PENDING, ""
            ib.save(update_fields=["status", "reject_reason"])
        log("ib_proof_added", actor=ib.client.user, client=ib.client, request=request, detail=f"{ib.code}: {len(files)} file(s)")
    return len(files)


def reject_ib(ib: IBProfile, *, reason: str, actor, request=None) -> IBProfile:
    if ib.status != IBProfile.Status.PENDING:
        raise AccountRuleError("Only a waiting application can be turned down.")
    ib.status, ib.reject_reason = IBProfile.Status.REJECTED, (reason or "").strip()[:255]
    ib.save(update_fields=["status", "reject_reason"])
    log("ib_rejected", actor=actor, client=ib.client, request=request, detail=f"{ib.code}: {ib.reject_reason}")
    return ib


def apply_for_ib(client: Client, *, website: str = "", notes: str = "", previous_broker: str = "", previous_clients: int = 0, request=None) -> IBProfile:
    ib, created = IBProfile.objects.get_or_create(client=client, defaults={"code": IBProfile.new_code(), "website": website[:200], "notes": notes[:255],
                                                                          "previous_broker": previous_broker[:120], "previous_clients": previous_clients})
    if created:
        log("ib_applied", actor=client.user, client=client, request=request, detail=ib.code)
    return ib


def approve_ib(ib: IBProfile, *, plan: IBPlan | None, payout_account: TradingAccount | None, actor, request=None) -> IBProfile:
    if payout_account is not None and payout_account.client_id != ib.client_id:
        raise AccountRuleError("The payout account must belong to the IB.")
    ib.status, ib.plan, ib.payout_account = IBProfile.Status.ACTIVE, plan or ib.plan, payout_account or ib.payout_account
    ib.approved_at, ib.approved_by, ib.reject_reason = timezone.now(), actor, ""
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
    if ib is None or ib.status != IBProfile.Status.ACTIVE or ib.plan is None:
        return None
    if deposit.type != Transaction.Type.DEPOSIT or deposit.status != Transaction.Status.COMPLETED:
        return None
    _maybe_cpa(deposit.client, ib)
    if ib.plan.deposit_percent <= 0:
        return None
    ref = f"tx:{deposit.pk}"
    if IBCommission.objects.filter(reference=ref).exists():
        return None
    amount = (deposit.amount * ib.plan.deposit_percent / Decimal("100")).quantize(Decimal("0.01"))
    if amount <= 0:
        return None
    c = IBCommission.objects.create(ib=ib, source_client=deposit.client, source_account=deposit.account, kind=IBCommission.Kind.DEPOSIT,
                                    reference=ref, base_amount=deposit.amount, amount=amount)
    _overrides(c)
    return c


def _record_spread(ib: IBProfile, acc: TradingAccount, d, spreads: dict, out: dict) -> None:
    """The IB's share of the spread on a closed trade made in a spread group, once per deal."""
    option = spreads.get(acc.group_id)
    ref = f"spread:{d.ticket}"
    if option is None or IBCommission.objects.filter(reference=ref).exists():
        return
    lots = Decimal(str(round(d.volume_lots, 4)))
    amount = (lots * option.usd_per_lot).quantize(Decimal("0.01"))
    if amount <= 0:
        return
    c = IBCommission.objects.create(ib=ib, source_client=acc.client, source_account=acc, kind=IBCommission.Kind.SPREAD, reference=ref,
                                    lots=lots, amount=amount, symbol=d.symbol,
                                    earned_at=timezone.datetime.fromtimestamp(d.time, tz=timezone.timezone.utc) if d.time else timezone.now())
    _overrides(c)
    out["commissions"] += 1


def set_spread(ib: IBProfile, option: IBSpreadOption | None, *, actor, request=None) -> IBProfile:
    if option is not None and not option.active:
        raise AccountRuleError("That spread option is not available.")
    ib.spread_option = option
    ib.save(update_fields=["spread_option"])
    log("ib_spread_set", actor=actor, client=ib.client, request=request, detail=f"{ib.code}: {option.name if option else 'broker default'}")
    return ib


def scan_lot_commissions(days: int = 2) -> dict:
    """Read closed trades of referred clients' live accounts from MT5 and record per-lot commissions once per deal."""
    out = {"ibs": 0, "accounts": 0, "deals": 0, "commissions": 0, "error": ""}
    now = int(time.time())
    frm = now - days * 86400
    ibs = IBProfile.objects.filter(status=IBProfile.Status.ACTIVE, plan__isnull=False).select_related("plan").prefetch_related("plan__rates")
    spreads = {o.group_id: o for o in IBSpreadOption.objects.filter(usd_per_lot__gt=0)}
    try:
        with get_manager_service() as svc:
            contracts = svc.contract_sizes() if ibs else {}
            standard = standard_sizes(contracts)
            for ib in ibs:
                out["ibs"] += 1
                accounts = TradingAccount.objects.filter(client__referred_by=ib, kind=TradingAccount.Kind.LIVE, backend=svc.backend)
                for acc in accounts:
                    out["accounts"] += 1
                    for d in svc.deals(acc.login, frm, now + 86400):
                        if d.action not in (0, 1) or d.entry not in (1, 2, 3) or d.volume_lots <= 0:
                            continue
                        out["deals"] += 1
                        _record_spread(ib, acc, d, spreads, out)
                        ref = f"deal:{d.ticket}"
                        if IBCommission.objects.filter(reference=ref).exists():
                            continue
                        lots = Decimal(str(round(rebate_lots(d.symbol, d.volume_lots, contracts.get(d.symbol), standard), 4)))
                        amount = (lots * ib.rate_for(d.symbol)).quantize(Decimal("0.01"))
                        if amount <= 0:
                            continue
                        c = IBCommission.objects.create(ib=ib, source_client=acc.client, source_account=acc, kind=IBCommission.Kind.LOT,
                                                        reference=ref, lots=lots, amount=amount, symbol=d.symbol,
                                                        earned_at=timezone.datetime.fromtimestamp(d.time, tz=timezone.timezone.utc) if d.time else timezone.now())
                        _overrides(c)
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
    from clients import wallet
    if wallet.wants_wallet(ib.client):
        with db_tx.atomic():
            payout = IBPayout.objects.create(ib=ib, amount=total, account=None, created_by=actor, ok=True)
            claimed = IBCommission.objects.filter(pk__in=[c.pk for c in pending], status=IBCommission.Status.PENDING).update(
                status=IBCommission.Status.PAID, payout=payout)
            if claimed != len(pending):
                raise AccountRuleError("These earnings are already being paid.")
            wallet.credit(ib.client, total, "ib", reference=f"ib:{payout.pk}", note=f"{len(pending)} partner earning(s)", actor=actor, request=request)
        if ib.payout_requested_at:
            ib.payout_requested_at = None
            ib.save(update_fields=["payout_requested_at"])
        log("ib_payout", actor=actor, client=ib.client, request=request, detail=f"{total} to wallet for {len(pending)} commission(s)")
        return payout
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
    if ib.payout_requested_at:
        ib.payout_requested_at = None
        ib.save(update_fields=["payout_requested_at"])
    IBCommission.objects.filter(pk__in=[c.pk for c in pending]).update(status=IBCommission.Status.PAID, payout=payout)
    log("ib_payout", actor=actor, client=ib.client, account=ib.payout_account, request=request, detail=f"{total} for {len(pending)} commission(s)")
    return payout


def run_commissions(*, days: int = 2, payout: bool = True, actor=None) -> dict:
    """The daily job: scan lots, then pay every IB whose plan has auto payout on."""
    result = scan_lot_commissions(days=days)
    result["payouts"] = []
    if payout:
        ready = models.Q(payout_account__isnull=False) | models.Q(client__reward_to="wallet")
        for ib in IBProfile.objects.filter(ready, status=IBProfile.Status.ACTIVE, plan__auto_payout=True).select_related("plan", "client"):
            if ib.plan.min_payout > 0 and ib.pending_total() < ib.plan.min_payout and not ib.payout_requested_at:
                result["payouts"].append((ib.code, f"below minimum payout {ib.plan.min_payout}"))
                continue
            try:
                p = pay_out(ib, actor=actor)
            except AccountRuleError as exc:
                result["payouts"].append((ib.code, f"error: {exc}"))
                continue
            if p is not None:
                result["payouts"].append((ib.code, f"{p.amount} {'ok' if p.ok else 'FAILED ' + p.error}"))
    return result
