"""The client's CRM wallet: rewards land here, and the client moves them to a real MT5 account when they choose.

The balance is changed only together with a ledger entry. A reference that already exists is never paid twice,
and money can only leave the wallet if the balance covers it at the moment of the update.
"""

from __future__ import annotations

import secrets
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import F

from mt5.manager_service import ManagerServiceError

from .models import Client, TradingAccount, Transaction, Wallet, WalletEntry, log


def wants_wallet(client: Client) -> bool:
    return client.reward_to == Client.RewardTo.WALLET


def balance_of(client: Client) -> Decimal:
    w = Wallet.objects.filter(client=client).first()
    return w.balance if w else Decimal("0")


def credit(client: Client, amount: Decimal, kind: str, *, reference: str, note: str = "", actor=None, request=None) -> WalletEntry:
    """Add a reward to the wallet once per reference."""
    from .services import AccountRuleError
    amount = Decimal(amount).quantize(Decimal("0.01"))
    if amount <= 0:
        raise AccountRuleError("Amount must be greater than zero.")
    try:
        with transaction.atomic():
            entry = WalletEntry.objects.create(client=client, amount=amount, kind=kind, reference=reference, note=note[:255])
            Wallet.objects.get_or_create(client=client)
            Wallet.objects.filter(client=client).update(balance=F("balance") + amount)
    except IntegrityError:
        return WalletEntry.objects.get(reference=reference)
    log("wallet_credit", actor=actor, client=client, request=request, detail=f"{amount} {kind}: {note}"[:250])
    return entry


def move_to_account(client: Client, account: TradingAccount, amount: Decimal, *, actor, request=None) -> Transaction:
    """Take money out of the wallet and add it to the client's own real MT5 account."""
    from .services import AccountRuleError, staff_post_transaction
    amount = Decimal(amount).quantize(Decimal("0.01"))
    if account.client_id != client.pk:
        raise AccountRuleError("That account does not belong to you.")
    if account.kind != TradingAccount.Kind.LIVE or account.status != "active":
        raise AccountRuleError("Wallet money can go to a real account only.")
    if amount <= 0:
        raise AccountRuleError("Amount must be greater than zero.")
    with transaction.atomic():
        taken = Wallet.objects.filter(client=client, balance__gte=amount).update(balance=F("balance") - amount)
        if not taken:
            raise AccountRuleError(f"Your wallet holds {balance_of(client):.2f} USD.")
        entry = WalletEntry.objects.create(client=client, amount=-amount, kind=WalletEntry.Kind.TO_MT5, note=f"To MT5 account {account.login}")
    try:
        tx = staff_post_transaction(account, Transaction.Type.WALLET_IN, amount, method="internal", reference=f"wallet {entry.pk}",
                                    note="From CRM wallet", actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        with transaction.atomic():
            Wallet.objects.filter(client=client).update(balance=F("balance") + amount)
            WalletEntry.objects.create(client=client, amount=amount, kind=WalletEntry.Kind.RETURNED,
                                       note=f"MT5 refused the transfer to {account.login}")
        log("wallet_transfer_failed", actor=actor, client=client, account=account, request=request, detail=str(exc)[:250])
        raise AccountRuleError("The transfer did not reach MT5, so the money is back in your wallet. Please try again or contact support.") from exc
    entry.transaction = tx
    entry.save(update_fields=["transaction"])
    log("wallet_to_mt5", actor=actor, client=client, account=account, request=request, detail=f"{amount} to {account.login}")
    return tx


# ---- the client moves money between their own accounts and the wallet --------------------------------------------------
# These are internal movements (method "internal"): they are not deposits or withdrawals, so they earn no bonus, no partner
# commission and are not counted in the deposit totals. Money is taken out first; if the second step fails, it is put back.

MAX_TRANSFER = Decimal("1000000")


def _money(value) -> Decimal:
    from .services import AccountRuleError
    try:
        amount = Decimal(str(value).strip()).quantize(Decimal("0.01"))
    except Exception:
        raise AccountRuleError("Enter an amount.") from None
    if not amount.is_finite() or amount <= 0:
        raise AccountRuleError("Amount must be greater than zero.")
    if amount > MAX_TRANSFER:
        raise AccountRuleError("That amount is too large for one transfer.")
    return amount


def _own_live_usd(client: Client, account: TradingAccount, what: str) -> None:
    from .services import AccountRuleError
    if account.client_id != client.pk:
        raise AccountRuleError("That account does not belong to you.")
    if account.kind != TradingAccount.Kind.LIVE or account.status != "active":
        raise AccountRuleError(f"{what} must be an active real account.")
    if account.currency != "USD":
        raise AccountRuleError("Transfers work for USD accounts only.")


def _may_send(client: Client, account: TradingAccount, amount: Decimal) -> None:
    """The account must hold the money as real balance, with enough free margin left, and carry no bonus credit."""
    from mt5.manager_service import get_manager_service
    from .services import AccountRuleError
    _own_live_usd(client, account, "The account you send from")
    if not client.kyc_approved:
        raise AccountRuleError("Moving money needs approved KYC.")
    try:
        with get_manager_service() as svc:
            if svc.backend != account.backend:
                raise ManagerServiceError("Account and server do not match.")
            state = svc.account_state(account.login)
    except ManagerServiceError:
        raise AccountRuleError("We could not read the balance of that account right now. Please try again in a moment.") from None
    if state.credit > 0:
        raise AccountRuleError(f"Account {account.login} carries bonus credit, so money cannot be moved out of it. Please contact support.")
    available = min(Decimal(str(state.balance)), Decimal(str(state.margin_free)))
    if amount > available:
        raise AccountRuleError(f"Only {max(available, Decimal('0')):.2f} USD can be moved out of {account.login} now (open trades keep some margin).")


def _put_back(account: TradingAccount, amount: Decimal, ref: str, *, actor, client: Client, request=None):
    """The second step failed: return the money to the account it left."""
    from .services import AccountRuleError, staff_post_transaction
    try:
        staff_post_transaction(account, Transaction.Type.DEPOSIT, amount, method="internal", reference=f"{ref} undone", note="Transfer undone", actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        log("transfer_stuck", actor=actor, client=client, account=account, request=request, detail=f"{amount} left {account.login} ({ref}) and could not be put back: {exc}"[:250])
        raise AccountRuleError(f"The transfer stopped half-way. Your money is safe: please contact support and give this reference: {ref}.") from exc


def move_to_wallet(client: Client, account: TradingAccount, amount, *, actor, request=None) -> Transaction:
    """Take money out of the client's own MT5 account and put it in the CRM wallet."""
    from core.locks import only_one
    from .services import AccountRuleError, staff_post_transaction
    amount = _money(amount)
    with only_one(f"transfer-client-{client.pk}"):
        _may_send(client, account, amount)
        ref = "TF-" + secrets.token_hex(3).upper()
        tx = staff_post_transaction(account, Transaction.Type.WITHDRAWAL, amount, method="internal", reference=f"to wallet {ref}", note="To CRM wallet", actor=actor, request=request)
        try:
            credit(client, amount, WalletEntry.Kind.FROM_MT5, reference=f"mt5out:{tx.pk}", note=f"From MT5 account {account.login}", actor=actor, request=request)
        except Exception as exc:
            _put_back(account, amount, ref, actor=actor, client=client, request=request)
            log("wallet_transfer_failed", actor=actor, client=client, account=account, request=request, detail=f"{ref}: {exc}"[:250])
            raise AccountRuleError("The transfer could not be completed, so your money is back in the account. Please try again or contact support.") from exc
    log("mt5_to_wallet", actor=actor, client=client, account=account, request=request, detail=f"{amount} from {account.login}, {ref}")
    return tx


def transfer_between_accounts(client: Client, source: TradingAccount, target: TradingAccount, amount, *, actor, request=None) -> tuple[Transaction, Transaction]:
    """Move money from one of the client's real MT5 accounts to another of theirs."""
    from core.locks import only_one
    from mt5.manager_service import ManagerServiceError as MT5Error
    from .services import AccountRuleError, staff_post_transaction
    amount = _money(amount)
    if source.pk == target.pk:
        raise AccountRuleError("Choose two different accounts.")
    with only_one(f"transfer-client-{client.pk}"):
        _own_live_usd(client, target, "The account you send to")
        _may_send(client, source, amount)
        ref = "TF-" + secrets.token_hex(3).upper()
        out = staff_post_transaction(source, Transaction.Type.WITHDRAWAL, amount, method="internal", reference=f"to {target.login} {ref}", note=f"To account {target.login}", actor=actor, request=request)
        try:
            into = staff_post_transaction(target, Transaction.Type.DEPOSIT, amount, method="internal", reference=f"from {source.login} {ref}", note=f"From account {source.login}", actor=actor, request=request)
        except (MT5Error, AccountRuleError) as exc:
            _put_back(source, amount, ref, actor=actor, client=client, request=request)
            log("transfer_failed", actor=actor, client=client, account=source, request=request, detail=f"{ref}: {exc}"[:250])
            raise AccountRuleError(f"The transfer to {target.login} did not go through, so your money is back in {source.login}.") from exc
    log("mt5_transfer", actor=actor, client=client, account=source, request=request, detail=f"{amount} from {source.login} to {target.login}, {ref}")
    return out, into
