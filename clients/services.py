"""Business rules around accounts: who may open what, and the audit trail. Thin layer over mt5.manager_service."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from mt5.manager_service import AccountCreated, ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, LeverageOption

from .models import Client, TradingAccount, log


class AccountRuleError(Exception):
    """A rule of the CRM refused the request (not an MT5 error)."""


def check_can_open(client: Client, mapping: GroupMapping, leverage: LeverageOption, kind: str) -> None:
    if kind not in (TradingAccount.Kind.LIVE, TradingAccount.Kind.DEMO):
        raise AccountRuleError("Unknown account kind.")
    if kind == TradingAccount.Kind.LIVE and not client.can_open_live:
        raise AccountRuleError("A live account needs approved KYC first.")
    if not mapping.open_for_new_accounts:
        raise AccountRuleError(f"Group {mapping.group.name} is not open for new accounts.")
    if mapping.kind != kind:
        raise AccountRuleError(f"Group {mapping.group.name} is mapped as {mapping.get_kind_display()}, not {kind}.")
    if not mapping.group.present_in_last_import:
        raise AccountRuleError(f"Group {mapping.group.name} is no longer on the MT5 server.")
    if not leverage.active:
        raise AccountRuleError(f"Leverage 1:{leverage.value} is not offered any more.")


def open_account(client: Client, mapping: GroupMapping, leverage: LeverageOption, kind: str,
                 *, actor=None, request=None) -> tuple[TradingAccount, AccountCreated]:
    """Create the MT5 account, record it, and return the one-time credentials."""
    check_can_open(client, mapping, leverage, kind)
    with get_manager_service() as svc:
        created = svc.create_account(
            name=client.full_name or client.user.username,
            email=client.email,
            group=mapping.group.name,
            leverage=leverage.value,
            country=client.country,
            phone=client.phone,
            comment=f"CRM client {client.pk}",
        )
        backend = svc.backend
    with transaction.atomic():
        account = TradingAccount.objects.create(
            client=client, login=created.login, group=mapping.group, product=mapping.product, kind=kind,
            leverage=leverage.value, currency=mapping.group.currency or "USD", created_by=actor, backend=backend,
        )
        log("account_created", actor=actor, client=client, account=account, request=request,
            detail=f"{kind} account {created.login} in {mapping.group.name} at 1:{leverage.value} ({backend})")
    return account, created


def reset_password(account: TradingAccount, *, actor, request=None, investor: bool = False) -> str:
    with get_manager_service() as svc:
        if svc.backend != account.backend:
            raise ManagerServiceError(
                f"Account {account.login} was created on the {account.backend} backend but the CRM is using {svc.backend}.")
        new = svc.set_password(account.login, investor=investor)
    log("password_reset", actor=actor, client=account.client, account=account, request=request,
        detail=("investor" if investor else "main") + " password reset and shown once")
    return new


def refresh_account(account: TradingAccount) -> TradingAccount:
    with get_manager_service() as svc:
        if svc.backend != account.backend:
            raise ManagerServiceError(
                f"Account {account.login} was created on the {account.backend} backend but the CRM is using {svc.backend}.")
        state = svc.account_state(account.login)
    account.last_balance, account.last_equity, account.last_credit = state.balance, state.equity, state.credit
    account.last_synced_at = timezone.now()
    account.save(update_fields=["last_balance", "last_equity", "last_credit", "last_synced_at"])
    return account


def submit_kyc(client: Client, *, request=None) -> None:
    if not client.documents.exists():
        raise AccountRuleError("Upload at least one document before submitting.")
    client.kyc_status = Client.KYC.PENDING
    client.kyc_submitted_at = timezone.now()
    client.kyc_reject_reason = ""
    client.save(update_fields=["kyc_status", "kyc_submitted_at", "kyc_reject_reason"])
    log("kyc_submitted", actor=client.user, client=client, request=request)


def review_kyc(client: Client, *, approve: bool, reviewer, reason: str = "", request=None) -> None:
    client.kyc_status = Client.KYC.APPROVED if approve else Client.KYC.REJECTED
    client.kyc_reviewed_at = timezone.now()
    client.kyc_reviewed_by = reviewer
    client.kyc_reject_reason = "" if approve else reason
    client.save(update_fields=["kyc_status", "kyc_reviewed_at", "kyc_reviewed_by", "kyc_reject_reason"])
    log("kyc_approved" if approve else "kyc_rejected", actor=reviewer, client=client, detail=reason, request=request)
