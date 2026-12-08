"""Apply bonus rules when a deposit completes; let clients claim the ones that need a claim."""

from __future__ import annotations

import time
from decimal import Decimal

from django.utils import timezone

from core.locks import only_one
from clients.models import Client, Transaction, log
from clients.services import AccountRuleError, staff_post_transaction
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import BonusAward, BonusRule


def _execute(award: BonusAward, actor=None, request=None) -> BonusAward:
    tx_type = Transaction.Type.BONUS if award.rule.form == BonusRule.Form.BONUS else Transaction.Type.CREDIT_IN
    from clients import wallet
    if award.rule.form == BonusRule.Form.BONUS and wallet.wants_wallet(award.client):
        wallet.credit(award.client, award.amount, "bonus", reference=f"bonus:{award.pk}", note=award.rule.name, actor=actor, request=request)
        award.status, award.error = BonusAward.Status.AWARDED, ""
        award.save()
        log("bonus_awarded", actor=actor, client=award.client, account=award.account, request=request, detail=f"{award.rule.name}: {award.amount} to wallet")
        return award
    try:
        tx = staff_post_transaction(award.account, tx_type, award.amount, method="internal",
                                    reference=f"offer {award.rule.pk}", note=f"{award.rule.name}" + (f" on deposit #{award.deposit_id}" if award.deposit_id else " (welcome)"),
                                    actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        award.status, award.error = BonusAward.Status.FAILED, str(exc)[:255]
        award.save()
        log("bonus_failed", actor=actor, client=award.client, account=award.account, request=request, detail=str(exc))
        return award
    award.status, award.bonus_transaction, award.error = BonusAward.Status.AWARDED, tx, ""
    if award.rule.valid_days and award.rule.form == BonusRule.Form.CREDIT and not award.expires_at:
        award.expires_at = timezone.now() + timezone.timedelta(days=award.rule.valid_days)
    award.save()
    log("bonus_awarded", actor=actor, client=award.client, account=award.account, request=request,
        detail=f"{award.rule.name}: {award.amount} {award.account.currency} as {tx_type}")
    return award


def apply_deposit_bonuses(deposit: Transaction, *, actor=None, request=None) -> list[BonusAward]:
    """Called after a deposit completes. Auto rules pay out now; claim rules create a claimable award."""
    out = []
    for rule in BonusRule.objects.filter(active=True, kind=BonusRule.Kind.DEPOSIT):
        ok, _ = rule.applies_to(deposit)
        if not ok:
            continue
        amount = rule.amount_for(deposit.amount)
        if amount <= 0:
            continue
        award = BonusAward.objects.create(rule=rule, client=deposit.client, account=deposit.account, deposit=deposit, amount=amount,
                                          status=BonusAward.Status.CLAIMABLE if rule.mode == BonusRule.Mode.CLAIM else BonusAward.Status.AWARDED)
        if rule.mode == BonusRule.Mode.AUTO:
            award = _execute(award, actor=actor, request=request)
        out.append(award)
    return out


def claim(award: BonusAward, *, actor, request=None) -> BonusAward:
    with only_one(f"bonus-{award.pk}"):
        award.refresh_from_db()
        return _claim(award, actor=actor, request=request)


def _claim(award, *, actor, request) -> BonusAward:
    if award.status != BonusAward.Status.CLAIMABLE:
        raise AccountRuleError("This offer was already claimed or is no longer available.")
    if not award.rule.is_live:
        award.status = BonusAward.Status.EXPIRED
        award.save(update_fields=["status"])
        raise AccountRuleError("This offer has ended.")
    if award.deposit_id and Transaction.objects.filter(account=award.account, type=Transaction.Type.WITHDRAWAL, status__in=("pending", "completed"),
                                                       requested_at__gte=award.deposit.requested_at).exists():
        award.status = BonusAward.Status.EXPIRED
        award.save(update_fields=["status"])
        raise AccountRuleError("This offer is no longer available because money was taken out after the deposit.")
    award.claimed_at = timezone.now()
    award.save(update_fields=["claimed_at"])
    return _execute(award, actor=actor, request=request)


def award_welcome_bonuses(client: Client, *, actor=None, request=None) -> list[BonusAward]:
    """Called when KYC is approved: fixed welcome bonuses go to the client's first live account."""
    out = []
    account = client.accounts.filter(kind="live", status="active").order_by("created_at").first()
    if account is None:
        return out
    for rule in BonusRule.objects.filter(active=True, kind=BonusRule.Kind.WELCOME):
        if not rule.is_live or rule.fixed_amount <= 0 or not rule.country_ok(client):
            continue
        if rule.product_id and account.product_id != rule.product_id:
            continue
        if BonusAward.objects.filter(rule=rule, client=client).exclude(status=BonusAward.Status.FAILED).exists():
            continue
        award = BonusAward.objects.create(rule=rule, client=client, account=account, deposit=None, amount=rule.fixed_amount,
                                          status=BonusAward.Status.CLAIMABLE if rule.mode == BonusRule.Mode.CLAIM else BonusAward.Status.AWARDED)
        if rule.mode == BonusRule.Mode.AUTO:
            award = _execute(award, actor=actor, request=request)
        out.append(award)
    return out


def _remove_credit(award: BonusAward, *, reason: str, actor=None, request=None) -> BonusAward:
    try:
        tx = staff_post_transaction(award.account, Transaction.Type.CREDIT_OUT, award.amount, method="internal",
                                    reference=f"offer {award.rule.pk} removed", note=f"{award.rule.name}: {reason}", actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        award.error = str(exc)[:255]
        award.save(update_fields=["error"])
        log("bonus_remove_failed", actor=actor, client=award.client, account=award.account, request=request, detail=str(exc))
        return award
    award.status, award.remove_tx, award.removed_at, award.error = BonusAward.Status.REMOVED, tx, timezone.now(), ""
    award.save()
    log("bonus_removed", actor=actor, client=award.client, account=award.account, request=request, detail=f"{award.rule.name}: {award.amount} ({reason})")
    return award


def _release(award: BonusAward, *, actor=None, request=None) -> BonusAward:
    """Credit becomes real balance: take the credit out and add the same amount as a bonus deal.

    Two MT5 operations. The credit-out is recorded on the award as soon as it succeeds (remove_tx), so a failure on the
    second step is resumed from the bonus step next time and the credit is never taken twice.
    """
    try:
        if award.remove_tx_id is None:
            out = staff_post_transaction(award.account, Transaction.Type.CREDIT_OUT, award.amount, method="internal",
                                         reference=f"offer {award.rule.pk} release", note=f"{award.rule.name}: trading condition met", actor=actor, request=request)
            award.remove_tx = out
            award.save(update_fields=["remove_tx"])
        tx = staff_post_transaction(award.account, Transaction.Type.BONUS, award.amount, method="internal",
                                    reference=f"offer {award.rule.pk} released", note=f"{award.rule.name}: released to balance", actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        award.error = str(exc)[:255]
        award.save(update_fields=["error"])
        log("bonus_release_failed", actor=actor, client=award.client, account=award.account, request=request, detail=str(exc))
        return award
    award.status, award.release_tx, award.released_at, award.error = BonusAward.Status.RELEASED, tx, timezone.now(), ""
    award.save()
    log("bonus_released", actor=actor, client=award.client, account=award.account, request=request, detail=f"{award.rule.name}: {award.amount} after {award.lots_traded} lots")
    return award


def check_bonus_conditions(*, actor=None) -> dict:
    """The bonus job: count closed lots since each credit award, release credit that met its trading condition, remove credit that expired."""
    out = {"checked": 0, "released": 0, "removed": 0, "error": ""}
    awards = BonusAward.objects.filter(status=BonusAward.Status.AWARDED, rule__form=BonusRule.Form.CREDIT).select_related("rule", "account", "client")
    now = timezone.now()
    try:
        with get_manager_service() as svc:
            for award in awards:
                if award.remove_tx_id is not None:
                    # a release that took the credit out but failed to add the bonus: finish it before anything else
                    out["checked"] += 1
                    if _release(award, actor=actor).status == BonusAward.Status.RELEASED:
                        out["released"] += 1
                    continue
                if award.rule.lots_to_release <= 0 and not award.expires_at:
                    continue
                out["checked"] += 1
                if award.rule.lots_to_release > 0 and award.account.backend == svc.backend:
                    frm = int(award.created_at.timestamp())
                    lots = Decimal("0")
                    for d in svc.deals(award.account.login, frm, int(time.time()) + 86400):
                        if d.action in (0, 1) and d.entry in (1, 2, 3) and d.volume_lots > 0:
                            lots += Decimal(str(round(d.volume_lots, 4)))
                    award.lots_traded = lots.quantize(Decimal("0.01"))
                    award.save(update_fields=["lots_traded"])
                    if award.lots_traded >= award.rule.required_lots(award.amount):
                        if _release(award, actor=actor).status == BonusAward.Status.RELEASED:
                            out["released"] += 1
                        continue
                if award.expires_at and award.expires_at <= now:
                    _remove_credit(award, reason="expired", actor=actor)
                    out["removed"] += 1
    except ManagerServiceError as exc:
        out["error"] = str(exc)
    return out


def remove_credit_on_withdrawal(withdrawal: Transaction, *, actor=None, request=None) -> list[BonusAward]:
    """Rules with remove_on_withdrawal: the credit on that account goes when the client takes money out."""
    out = []
    for award in BonusAward.objects.filter(status=BonusAward.Status.AWARDED, account=withdrawal.account, rule__form=BonusRule.Form.CREDIT,
                                           rule__remove_on_withdrawal=True).select_related("rule", "account", "client"):
        out.append(_remove_credit(award, reason=f"withdrawal #{withdrawal.pk}", actor=actor, request=request))
    return out
