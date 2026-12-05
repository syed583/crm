"""Apply bonus rules when a deposit completes; let clients claim the ones that need a claim."""

from __future__ import annotations

from django.utils import timezone

from clients.models import Transaction, log
from clients.services import AccountRuleError, staff_post_transaction
from mt5.manager_service import ManagerServiceError

from .models import BonusAward, BonusRule


def _execute(award: BonusAward, actor=None, request=None) -> BonusAward:
    tx_type = Transaction.Type.BONUS if award.rule.form == BonusRule.Form.BONUS else Transaction.Type.CREDIT_IN
    try:
        tx = staff_post_transaction(award.account, tx_type, award.amount, method="internal",
                                    reference=f"offer {award.rule.pk}", note=f"{award.rule.name} on deposit #{award.deposit_id}",
                                    actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        award.status, award.error = BonusAward.Status.FAILED, str(exc)[:255]
        award.save()
        log("bonus_failed", actor=actor, client=award.client, account=award.account, request=request, detail=str(exc))
        return award
    award.status, award.bonus_transaction, award.error = BonusAward.Status.AWARDED, tx, ""
    award.save()
    log("bonus_awarded", actor=actor, client=award.client, account=award.account, request=request,
        detail=f"{award.rule.name}: {award.amount} {award.account.currency} as {tx_type}")
    return award


def apply_deposit_bonuses(deposit: Transaction, *, actor=None, request=None) -> list[BonusAward]:
    """Called after a deposit completes. Auto rules pay out now; claim rules create a claimable award."""
    out = []
    for rule in BonusRule.objects.filter(active=True):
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
    if award.status != BonusAward.Status.CLAIMABLE:
        raise AccountRuleError("This offer was already claimed or is no longer available.")
    if not award.rule.is_live:
        award.status = BonusAward.Status.EXPIRED
        award.save(update_fields=["status"])
        raise AccountRuleError("This offer has ended.")
    award.claimed_at = timezone.now()
    award.save(update_fields=["claimed_at"])
    return _execute(award, actor=actor, request=request)
