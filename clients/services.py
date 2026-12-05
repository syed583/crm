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
    if mapping.group.connection_enabled is False:
        raise AccountRuleError(
            f"Group {mapping.group.name} has client connections disabled on the MT5 server (group permission "
            "'Enable connection' is off), so accounts in it could not log in. Enable it in MT5 Administrator or pick another group.")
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


# ---------------------------------------------------------------- money movements

from decimal import Decimal  # noqa: E402

from mt5.manager_service import DEAL_BALANCE, DEAL_BONUS, DEAL_CORRECTION, DEAL_CREDIT  # noqa: E402

from .models import Transaction  # noqa: E402

MT5_ACTION_FOR_TYPE = {
    Transaction.Type.DEPOSIT: DEAL_BALANCE,
    Transaction.Type.WITHDRAWAL: DEAL_BALANCE,
    Transaction.Type.CREDIT_IN: DEAL_CREDIT,
    Transaction.Type.CREDIT_OUT: DEAL_CREDIT,
    Transaction.Type.BONUS: DEAL_BONUS,
    Transaction.Type.ADJUSTMENT: DEAL_CORRECTION,
}
CLIENT_ALLOWED_TYPES = (Transaction.Type.DEPOSIT, Transaction.Type.WITHDRAWAL)


def request_transaction(client: Client, account: TradingAccount, type_: str, amount: Decimal, *, method: str,
                        reference: str = "", note: str = "", actor, request=None) -> Transaction:
    """A client asks for a deposit or withdrawal. Nothing moves until staff approve."""
    if account.client_id != client.pk:
        raise AccountRuleError("That account does not belong to this client.")
    if account.kind != TradingAccount.Kind.LIVE:
        raise AccountRuleError("Deposits and withdrawals apply to live accounts only.")
    if type_ not in CLIENT_ALLOWED_TYPES:
        raise AccountRuleError("Clients can request deposits and withdrawals only.")
    if amount <= 0:
        raise AccountRuleError("Amount must be greater than zero.")
    if type_ == Transaction.Type.WITHDRAWAL:
        if not client.kyc_approved:
            raise AccountRuleError("Withdrawals need approved KYC.")
        try:
            refresh_account(account)
        except ManagerServiceError:
            pass  # fall back to the last known figure
        available = Decimal(str(account.last_balance or 0.0))
        pending = sum((t.amount for t in account.transactions.filter(
            type=Transaction.Type.WITHDRAWAL, status=Transaction.Status.PENDING)), Decimal("0"))
        if amount + pending > available:
            raise AccountRuleError(f"Only {available - pending:.2f} {account.currency} is available to withdraw.")
    tx = Transaction.objects.create(client=client, account=account, type=type_, amount=amount, currency=account.currency,
                                    method=method, reference=reference[:120], client_note=note[:255], requested_by=actor)
    log(f"{type_}_requested", actor=actor, client=client, account=account, request=request,
        detail=f"{amount} {account.currency} via {method} {reference}".strip())
    return tx


def execute_transaction(tx: Transaction, *, actor, note: str = "", request=None) -> Transaction:
    """Staff approve: perform the balance operation on MT5 and record the deal ticket."""
    if tx.status != Transaction.Status.PENDING:
        raise AccountRuleError("This transaction was already processed.")
    account = tx.account
    amount = tx.signed_amount
    comment = f"CRM {tx.get_type_display()} #{tx.pk}"
    try:
        with get_manager_service() as svc:
            if svc.backend != account.backend:
                raise ManagerServiceError(
                    f"Account {account.login} lives on the {account.backend} backend but the CRM is using {svc.backend}.")
            ticket = svc.balance_operation(account.login, amount, MT5_ACTION_FOR_TYPE[tx.type], comment)
            state = svc.account_state(account.login)
    except ManagerServiceError as exc:
        tx.status = Transaction.Status.FAILED
        tx.mt5_error = str(exc)[:255]
        tx.reviewed_by, tx.reviewed_at, tx.staff_note = actor, timezone.now(), note[:255]
        tx.save()
        log("transaction_failed", actor=actor, client=tx.client, account=account, request=request, detail=f"#{tx.pk} {exc}")
        raise
    tx.status = Transaction.Status.COMPLETED
    tx.mt5_deal = ticket or None
    tx.balance_after = state.balance
    tx.reviewed_by, tx.reviewed_at, tx.staff_note = actor, timezone.now(), note[:255]
    tx.save()
    account.last_balance, account.last_equity, account.last_credit = state.balance, state.equity, state.credit
    account.last_synced_at = timezone.now()
    account.save(update_fields=["last_balance", "last_equity", "last_credit", "last_synced_at"])
    log("transaction_completed", actor=actor, client=tx.client, account=account, request=request,
        detail=f"#{tx.pk} {tx.get_type_display()} {tx.amount} {tx.currency}, MT5 deal {ticket}")
    return tx


def reject_transaction(tx: Transaction, *, actor, note: str, request=None) -> Transaction:
    if tx.status != Transaction.Status.PENDING:
        raise AccountRuleError("This transaction was already processed.")
    tx.status = Transaction.Status.REJECTED
    tx.reviewed_by, tx.reviewed_at, tx.staff_note = actor, timezone.now(), note[:255]
    tx.save()
    log("transaction_rejected", actor=actor, client=tx.client, account=tx.account, request=request, detail=f"#{tx.pk} {note}")
    return tx


def staff_post_transaction(account: TradingAccount, type_: str, amount: Decimal, *, method: str, reference: str,
                           note: str, actor, request=None) -> Transaction:
    """Staff record and execute a movement in one step (e.g. a bank deposit that arrived)."""
    if amount <= 0:
        raise AccountRuleError("Amount must be greater than zero.")
    if type_ not in MT5_ACTION_FOR_TYPE:
        raise AccountRuleError("Unknown transaction type.")
    tx = Transaction.objects.create(client=account.client, account=account, type=type_, amount=amount,
                                    currency=account.currency, method=method, reference=reference[:120],
                                    staff_note=note[:255], requested_by=actor)
    log(f"{type_}_posted", actor=actor, client=account.client, account=account, request=request,
        detail=f"{amount} {account.currency} via {method} {reference}".strip())
    return execute_transaction(tx, actor=actor, note=note, request=request)


def account_overview(account: TradingAccount, days: int = 30) -> dict:
    """Live figures for the balance view: state, open positions, recent deals. Falls back to cached state on error."""
    import time

    out = {"state": None, "positions": [], "deals": [], "error": "", "live": False}
    try:
        with get_manager_service() as svc:
            if svc.backend != account.backend:
                raise ManagerServiceError(f"Account is on the {account.backend} backend; CRM uses {svc.backend}.")
            out["state"] = svc.account_state(account.login)
            out["positions"] = svc.positions(account.login)
            now = int(time.time())
            out["deals"] = sorted(svc.deals(account.login, now - days * 86400, now + 86400), key=lambda d: -d.time)
            out["live"] = True
        account.last_balance, account.last_equity, account.last_credit = out["state"].balance, out["state"].equity, out["state"].credit
        account.last_synced_at = timezone.now()
        account.save(update_fields=["last_balance", "last_equity", "last_credit", "last_synced_at"])
    except ManagerServiceError as exc:
        out["error"] = str(exc)
    trades = [d for d in out["deals"] if d.action in (0, 1) and d.entry in (1, 2, 3)]
    out["summary"] = {
        "closed_trades": len(trades),
        "profit": round(sum(d.profit for d in trades), 2),
        "swap": round(sum(d.swap for d in out["deals"] if d.action in (0, 1)), 2),
        "commission": round(sum(d.commission for d in out["deals"] if d.action in (0, 1)), 2),
        "deposits": round(sum(d.profit for d in out["deals"] if d.action == 2 and d.profit > 0), 2),
        "withdrawals": round(-sum(d.profit for d in out["deals"] if d.action == 2 and d.profit < 0), 2),
        "floating": round(sum(p.profit for p in out["positions"]), 2),
    }
    return out
