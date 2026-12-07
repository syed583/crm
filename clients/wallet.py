"""The client's CRM wallet: rewards land here, and the client moves them to a real MT5 account when they choose.

The balance is changed only together with a ledger entry. A reference that already exists is never paid twice,
and money can only leave the wallet if the balance covers it at the moment of the update.
"""

from __future__ import annotations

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
