"""Business rules around accounts: who may open what, and the audit trail. Thin layer over mt5.manager_service."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from mt5.manager_service import AccountCreated, ManagerServiceError, get_manager_service
from mt5.models import MAX_LEVERAGE, GroupMapping, LeverageOption

from .models import Client, KYCDocument, TradingAccount, log


class AccountRuleError(Exception):
    """A rule of the CRM refused the request (not an MT5 error)."""


def _sync_stage(client) -> None:
    """Move the client's pipeline card when facts change (KYC submitted, first deposit)."""
    try:
        from sales.services import sync_stage_from_client
        sync_stage_from_client(client)
    except Exception:  # never let a pipeline hiccup block a money or KYC action
        pass


def check_can_open(client: Client, mapping: GroupMapping, leverage: LeverageOption, kind: str, *, by_staff: bool = False) -> None:
    if kind not in (TradingAccount.Kind.LIVE, TradingAccount.Kind.DEMO):
        raise AccountRuleError("Unknown account kind.")
    if kind == TradingAccount.Kind.LIVE and not client.can_open_live:
        raise AccountRuleError("This client cannot open a live account.")
    from core.access import is_blocked
    if is_blocked(client.country):
        raise AccountRuleError(f"We cannot open accounts for residents of {client.country}.")
    if not mapping.open_for_new_accounts and not by_staff:      # staff may open in any group; clients only in the open ones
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
    if leverage.value > MAX_LEVERAGE:
        raise AccountRuleError(f"Leverage is offered up to 1:{MAX_LEVERAGE} only.")
    top = mapping.product.max_leverage if mapping.product else None
    if top and leverage.value > top:
        raise AccountRuleError(f"{mapping.product.name} accounts offer leverage up to 1:{top}.")


def open_account(client: Client, mapping: GroupMapping, leverage: LeverageOption, kind: str,
                 *, actor=None, request=None, by_staff: bool = False) -> tuple[TradingAccount, AccountCreated]:
    """Create the MT5 account, record it, and return the one-time credentials. by_staff: any group, not only the client-open ones."""
    check_can_open(client, mapping, leverage, kind, by_staff=by_staff)
    group = referral_group(client, mapping, kind)
    from . import login_series
    details = dict(name=client.full_name or client.user.username, email=client.email, group=group.name, leverage=leverage.value,
                   country=client.country, phone=client.phone, comment=f"CRM client {client.pk}")
    series = login_series.live_series()
    with get_manager_service() as svc:
        if kind == TradingAccount.Kind.LIVE and series:
            created = login_series.create_live(svc, series, **details)     # the live series: the number shows it is live
        else:
            created = svc.create_account(**details)                         # MT5 numbers it from its automatic range
        backend = svc.backend
    with transaction.atomic():
        account = TradingAccount.objects.create(
            client=client, login=created.login, group=group, product=mapping.product, kind=kind,
            leverage=leverage.value, currency=group.currency or "USD", created_by=actor, backend=backend,
        )
        log("account_created", actor=actor, client=client, account=account, request=request,
            detail=f"{kind} account {created.login} in {group.name} at 1:{leverage.value} ({backend})")
        if series and kind == TradingAccount.Kind.LIVE and not login_series.in_live_series(created.login):
            log("live_login_not_in_series", client=client, account=account,
                detail=f"MT5 gave live account {created.login} a number outside the live series {series[0]}-{series[1]}")
        elif series and kind != TradingAccount.Kind.LIVE and login_series.in_live_series(created.login):
            log("demo_login_in_live_series", client=client, account=account,
                detail=f"MT5 gave demo account {created.login} a number inside the live series {series[0]}-{series[1]}: "
                       "ask the MT5 administrator to keep the automatic range outside it")
    account.removed_demos = []
    account.demo_funded = 0.0
    if kind == TradingAccount.Kind.DEMO:
        account.demo_funded = _fund_demo(account, created.login, client, actor, request)
    if kind == TradingAccount.Kind.LIVE:
        from . import demo_cleanup
        try:
            if demo_cleanup.mode() == demo_cleanup.LIVE_OPENED:
                account.removed_demos = demo_cleanup.remove_demo_accounts(client, actor=actor, request=request, reason="the client now has a live account")
        except Exception as exc:       # the live account is already open: a cleanup problem must never undo or hide that
            log("demo_account_kept", actor=actor, client=client, request=request, detail=f"demo cleanup failed: {type(exc).__name__}"[:250])
    return account, created


def demo_start_balance() -> int | float:
    """Practice money a new demo account starts with (Settings > General). 0 = none; anything that is not a number from 0 to
    1,000,000 falls back to the default, 10,000."""
    from core.models import Setting
    text = str(Setting.get("demo_start_balance") or "").strip().replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return 10000
    if not 0 <= value <= 1_000_000:
        return 10000
    return int(value) if value == int(value) else round(value, 2)


def _fund_demo(account: TradingAccount, login: int, client: Client, actor, request) -> float:
    """Give a new demo account its practice money. This is a plain MT5 balance entry, not a CRM deposit: no wallet, no deposit report,
    no partner commission. A failure never undoes the account: it is logged and staff can add the money by hand."""
    amount = demo_start_balance()
    if not amount:
        return 0.0
    try:
        with get_manager_service() as svc:
            svc.balance_operation(login, float(amount), DEAL_BALANCE, "Demo starting balance")
            state = svc.account_state(login)
        account.last_balance, account.last_equity, account.last_credit = state.balance, state.equity, state.credit
        account.last_synced_at = timezone.now()
        account.save(update_fields=["last_balance", "last_equity", "last_credit", "last_synced_at"])
        log("demo_funded", actor=actor, client=client, account=account, request=request, detail=f"demo account {login} started with {amount} {account.currency}"[:250])
        return float(amount)
    except Exception as exc:                          # noqa: BLE001 - the account exists; only the practice money is missing
        log("demo_funding_failed", actor=actor, client=client, account=account, request=request,
            detail=f"demo account {login} got no starting balance ({type(exc).__name__}: {str(exc)[:160]})"[:250])
        return 0.0


def open_signup_demo(client: Client, request=None):
    """The one demo account every new client gets right at sign-up, in the first demo group open for new accounts.
    Returns (account, one-time credentials), or None when it could not be done: no demo group is open (set one on Group mapping or run
    manage.py open_demo_groups), MT5 did not answer, or the client already has one. Never raises: signing up must not fail because of it,
    and the client can still open it from their home page. Every miss is logged as 'demo_not_available'."""
    from .models import active_leverages, openable_mappings
    try:
        if client.accounts.filter(kind=TradingAccount.Kind.DEMO, status="active").exists():
            return None
        mapping = openable_mappings(TradingAccount.Kind.DEMO).first()
        if mapping is None:
            log("demo_not_available", client=client, detail="No demo group is open for new accounts: open one on Group mapping "
                                                             "or run manage.py open_demo_groups --apply")
            return None
        levels = list(active_leverages())
        top = mapping.product.max_leverage if mapping.product else None
        if top:
            levels = [lv for lv in levels if lv.value <= top]
        leverage = mapping.default_leverage if mapping.default_leverage in levels else (levels[0] if levels else None)
        if leverage is None:
            log("demo_not_available", client=client, detail="No leverage is offered for the demo group")
            return None
        return open_account(client, mapping, leverage, TradingAccount.Kind.DEMO, actor=None, request=request)
    except Exception as exc:                                  # noqa: BLE001 - AccountRuleError, MT5 errors, anything: the client still signs up
        log("demo_not_available", client=client, detail=f"The demo account could not be opened ({type(exc).__name__}: {str(exc)[:160]})"[:250])
        return None


def referral_group(client: Client, mapping: GroupMapping, kind: str):
    """A live account of an IB's client opens in the IB's group (its own group, or the spread group it chose)."""
    ib = client.referred_by
    if kind != "live" or ib is None or ib.status != "active":
        return mapping.group
    from ib.services import ib_target_group
    group = ib_target_group(ib)              # the IB's own group, else the spread group the IB chose
    if group is None:
        return mapping.group
    if not group.present_in_last_import or not group.connection_enabled or (group.currency or "USD") != (mapping.group.currency or "USD"):
        return mapping.group
    return group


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
    account.last_balance, account.last_equity, account.last_credit, account.last_profit = state.balance, state.equity, state.credit, state.profit
    account.last_synced_at = timezone.now()
    account.save(update_fields=["last_balance", "last_equity", "last_credit", "last_profit", "last_synced_at"])
    return account


def submit_kyc(client: Client, *, request=None) -> None:
    if not client.documents.exists():
        raise AccountRuleError("Upload at least one document before submitting.")
    client.kyc_status = Client.KYC.PENDING
    client.kyc_submitted_at = timezone.now()
    client.kyc_reject_reason = ""
    client.save(update_fields=["kyc_status", "kyc_submitted_at", "kyc_reject_reason"])
    log("kyc_submitted", actor=client.user, client=client, request=request)
    _sync_stage(client)
    from . import kyc_sumsub
    if kyc_sumsub.person_flow(client):             # Sumsub is the main check: send it the documents now
        kyc_sumsub.start(client, actor=client.user, request=request)


APPROVAL_NOTE = "Accepted with the KYC approval"


def accept_documents_with_approval(client: Client, *, actor=None, request=None) -> int:
    """The client's KYC is approved: documents still pending from before the approval become accepted.
    Rejected documents stay rejected, and anything uploaded after the approval still waits for review."""
    pending = client.documents.filter(status=KYCDocument.Status.PENDING)
    if client.kyc_reviewed_at:
        pending = pending.filter(uploaded_at__lte=client.kyc_reviewed_at)
    ids = list(pending.values_list("pk", flat=True))
    if not ids:
        return 0
    KYCDocument.objects.filter(pk__in=ids, review_note="").update(review_note=APPROVAL_NOTE)
    KYCDocument.objects.filter(pk__in=ids).update(status=KYCDocument.Status.ACCEPTED)
    log("kyc_documents_accepted", actor=actor, client=client, request=request, detail=f"{len(ids)} pending document(s) accepted with the KYC approval")
    return len(ids)


def review_kyc(client: Client, *, approve: bool, reviewer, reason: str = "", request=None, override: bool = False) -> None:
    """override: a person approves although Sumsub answered RED. Allowed only then, with a reason, and written to the log with Sumsub's own reason."""
    from . import kyc_sumsub
    if override:
        if not approve or reviewer is None:
            raise AccountRuleError("An override is an approval by a named person.")
        if not (kyc_sumsub.person_flow(client) and client.sumsub_answer == "RED"):
            raise AccountRuleError("Staff can approve against Sumsub only when Sumsub's answer is RED.")
        if len((reason or "").strip()) < 10:
            raise AccountRuleError("Write why you approve although Sumsub rejected (at least a short sentence).")
        log("kyc_sumsub_override", actor=reviewer, client=client, request=request,
            detail=f"Approved by staff although Sumsub said RED ({client.sumsub_reject_type or 'no type'}: {client.sumsub_note[:120]}). Reason: {reason.strip()[:120]}")
    elif approve and kyc_sumsub.person_flow(client) and reviewer is not None:
        raise AccountRuleError("KYC is approved only by Sumsub's own result. Staff cannot approve a client.")
    elif approve and kyc_sumsub.person_flow(client) and client.sumsub_answer != "GREEN":
        raise AccountRuleError("Not approved: Sumsub has not given a green result for this client yet.")
    client.kyc_status = Client.KYC.APPROVED if approve else Client.KYC.REJECTED
    client.kyc_reviewed_at = timezone.now()
    client.kyc_reviewed_by = reviewer
    client.kyc_reject_reason = "" if approve else reason
    client.save(update_fields=["kyc_status", "kyc_reviewed_at", "kyc_reviewed_by", "kyc_reject_reason"])
    log("kyc_approved" if approve else "kyc_rejected", actor=reviewer, client=client, detail=("override: " + reason) if override else reason, request=request)
    if approve:
        accept_documents_with_approval(client, actor=reviewer, request=request)
    _sync_stage(client)
    if approve:
        try:
            from promotions.services import award_welcome_bonuses
            award_welcome_bonuses(client, actor=reviewer, request=request)
        except Exception as exc:  # pragma: no cover
            log("bonus_hook_error", actor=reviewer, client=client, request=request, detail=str(exc)[:255])


# ---------------------------------------------------------------- money movements

from decimal import Decimal  # noqa: E402

from mt5.manager_service import DEAL_BALANCE, DEAL_BONUS, DEAL_CORRECTION, DEAL_CREDIT  # noqa: E402

from .models import Transaction  # noqa: E402

MT5_ACTION_FOR_TYPE = {
    Transaction.Type.DEPOSIT: DEAL_BALANCE,
    Transaction.Type.WITHDRAWAL: DEAL_BALANCE,
    Transaction.Type.CREDIT_IN: DEAL_CREDIT,
    Transaction.Type.CREDIT_OUT: DEAL_CREDIT,
    Transaction.Type.WALLET_IN: DEAL_BALANCE,
    Transaction.Type.BONUS: DEAL_BONUS,
    Transaction.Type.ADJUSTMENT: DEAL_CORRECTION,
    Transaction.Type.IB_COMMISSION: DEAL_BALANCE,
}
CLIENT_ALLOWED_TYPES = (Transaction.Type.DEPOSIT, Transaction.Type.WITHDRAWAL)


def request_transaction(client: Client, account: TradingAccount, type_: str, amount: Decimal, *, method: str,
                        reference: str = "", note: str = "", promo_code: str = "", payout: dict | None = None, actor, request=None) -> Transaction:
    """A client asks for a deposit or withdrawal. Nothing moves until staff approve."""
    from core.crypto import seal
    if account.client_id != client.pk:
        raise AccountRuleError("That account does not belong to this client.")
    if account.kind != TradingAccount.Kind.LIVE:
        raise AccountRuleError("Deposits and withdrawals apply to live accounts only.")
    if type_ not in CLIENT_ALLOWED_TYPES:
        raise AccountRuleError("Clients can request deposits and withdrawals only.")
    if amount <= 0:
        raise AccountRuleError("Amount must be greater than zero.")
    from core.access import is_blocked
    if type_ == Transaction.Type.DEPOSIT and is_blocked(client.country):
        raise AccountRuleError(f"We cannot accept deposits from residents of {client.country}.")
    least = account.product.min_deposit if account.product else 0
    if (type_ == Transaction.Type.DEPOSIT and least and amount < least
            and not account.transactions.filter(type=Transaction.Type.DEPOSIT, status=Transaction.Status.COMPLETED).exists()):
        raise AccountRuleError(f"The first deposit on a {account.product.name} account is at least {least} {account.currency}.")
    if type_ == Transaction.Type.WITHDRAWAL:
        if not client.kyc_approved:
            raise AccountRuleError("Withdrawals need approved KYC.")
        try:
            refresh_account(account)
        except ManagerServiceError:
            pass  # fall back to the last known figure
        available = Decimal(str(account.last_balance or 0.0))
        from trading import pamm_guard
        fund = pamm_guard.fund_of(account)
        if fund is not None and pamm_guard.investor_units(fund) > 0:
            from trading.services import update_nav
            try:
                nav = update_nav(fund)
            except ManagerServiceError:
                nav = fund.last_nav
            available = min(available, pamm_guard.manager_value(fund, nav))   # only the manager's own share
        pending = sum((t.amount for t in account.transactions.filter(
            type=Transaction.Type.WITHDRAWAL, status=Transaction.Status.PENDING)), Decimal("0"))
        if amount + pending > available:
            raise AccountRuleError(f"Only {available - pending:.2f} {account.currency} is available to withdraw.")
    tx = Transaction.objects.create(client=client, account=account, type=type_, amount=amount, currency=account.currency,
                                    method=method, reference=reference[:120], promo_code=(promo_code or '').strip()[:30], payout_sealed=seal(payout or {}), client_note=note[:255], requested_by=actor)
    log(f"{type_}_requested", actor=actor, client=client, account=account, request=request,
        detail=f"{amount} {account.currency} via {method} {reference}".strip())
    return tx


def execute_transaction(tx: Transaction, *, actor, note: str = "", request=None, comment: str = "") -> Transaction:
    """Staff approve: perform the balance operation on MT5 and record the deal ticket.

    Only one decision on a request runs at a time. A second click, a second person, or the payment gateway arriving at the same moment
    waits here, and then looks at the request as it is now (not as their page showed it), so the money moves once."""
    from core.locks import only_one
    with only_one(f"transaction-{tx.pk % 64}"):
        tx.refresh_from_db(fields=["status"])
        return _execute_transaction(tx, actor=actor, note=note, request=request, comment=comment)


def _execute_transaction(tx: Transaction, *, actor, note: str = "", request=None, comment: str = "") -> Transaction:
    if tx.status != Transaction.Status.PENDING:
        raise AccountRuleError("This transaction was already processed.")
    account = tx.account
    amount = tx.signed_amount
    wanted_comment = comment
    comment = f"CRM {tx.get_type_display()} #{tx.pk}"
    if tx.reference and tx.type in (Transaction.Type.CREDIT_IN, Transaction.Type.CREDIT_OUT, Transaction.Type.BONUS):
        comment = f"CRM#{tx.pk} {tx.reference}"[:31]      # the reference shows in MT5 too
    if wanted_comment:                                     # a settlement writes its own MT5 comment
        comment = wanted_comment[:31]
    from trading import pamm_guard
    try:
        pamm = pamm_guard.before(tx)   # a PAMM manager can never take investors' money
        with get_manager_service() as svc:
            if svc.backend != account.backend:
                raise ManagerServiceError(
                    f"Account {account.login} lives on the {account.backend} backend but the CRM is using {svc.backend}.")
            ticket = svc.balance_operation(account.login, amount, MT5_ACTION_FOR_TYPE[tx.type], comment)
            try:
                state = svc.account_state(account.login)
            except ManagerServiceError:
                state = None   # the money has moved; only the follow-up reading failed
    except ManagerServiceError as exc:
        tx.status = Transaction.Status.FAILED
        tx.mt5_error = str(exc)[:255]
        tx.reviewed_by, tx.reviewed_at, tx.staff_note = actor, timezone.now(), note[:255]
        tx.save()
        log("transaction_failed", actor=actor, client=tx.client, account=account, request=request, detail=f"#{tx.pk} {exc}")
        raise
    pamm_guard.after(tx, pamm)
    tx.status = Transaction.Status.COMPLETED
    tx.mt5_deal = ticket or None
    tx.balance_after = state.balance if state else None
    tx.reviewed_by, tx.reviewed_at, tx.staff_note = actor, timezone.now(), note[:255]
    tx.save()
    if state:
        account.last_balance, account.last_equity, account.last_credit = state.balance, state.equity, state.credit
        account.last_synced_at = timezone.now()
        account.save(update_fields=["last_balance", "last_equity", "last_credit", "last_synced_at"])
    log("transaction_completed", actor=actor, client=tx.client, account=account, request=request,
        detail=f"#{tx.pk} {tx.get_type_display()} {tx.amount} {tx.currency}, MT5 deal {ticket}")
    _sync_stage(tx.client)
    if tx.type == Transaction.Type.DEPOSIT:
        _after_deposit(tx, actor=actor, request=request)
    elif tx.type == Transaction.Type.WITHDRAWAL:
        _after_withdrawal(tx, actor=actor, request=request)
    return tx


def _after_withdrawal(tx, *, actor=None, request=None) -> None:
    """Offers whose credit is removed on withdrawal. Failures are logged, never raised.

    Internal movements (PAMM transfers, copy-trading fees, competition entry fees, corrections) are not client withdrawals.
    """
    if tx.method == Transaction.Method.INTERNAL:
        return
    try:
        from promotions.services import remove_credit_on_withdrawal
        remove_credit_on_withdrawal(tx, actor=actor, request=request)
    except Exception as exc:  # pragma: no cover
        log("bonus_hook_error", actor=actor, client=tx.client, account=tx.account, request=request, detail=str(exc)[:255])


def _after_deposit(tx, *, actor=None, request=None) -> None:
    """Offers and IB commissions triggered by a completed deposit. Failures are logged, never raised.

    Internal movements (PAMM transfers, fee income, corrections) are not client deposits and earn nothing.
    """
    if tx.method == Transaction.Method.INTERNAL:
        return
    try:
        from . import demo_cleanup
        first = not tx.client.transactions.filter(type=Transaction.Type.DEPOSIT, status=Transaction.Status.COMPLETED).exclude(pk=tx.pk).exclude(method=Transaction.Method.INTERNAL).exists()
        if first and demo_cleanup.mode() == demo_cleanup.FIRST_DEPOSIT:
            demo_cleanup.remove_demo_accounts(tx.client, actor=actor, request=request, reason="the client made a first deposit")
    except Exception as exc:  # pragma: no cover
        log("demo_account_kept", actor=actor, client=tx.client, request=request, detail=f"demo cleanup failed: {type(exc).__name__}"[:250])
    try:
        from promotions.services import apply_deposit_bonuses
        apply_deposit_bonuses(tx, actor=actor, request=request)
    except Exception as exc:  # pragma: no cover
        log("bonus_hook_error", actor=actor, client=tx.client, account=tx.account, request=request, detail=str(exc)[:255])
    try:
        from ib.services import record_deposit_commission
        record_deposit_commission(tx)
    except Exception as exc:  # pragma: no cover
        log("ib_hook_error", actor=actor, client=tx.client, account=tx.account, request=request, detail=str(exc)[:255])


def reject_transaction(tx: Transaction, *, actor, note: str, request=None) -> Transaction:
    from core.locks import only_one
    with only_one(f"transaction-{tx.pk % 64}"):         # the same lock as an approval: reject and approve cannot both win
        tx.refresh_from_db(fields=["status"])
        if tx.status != Transaction.Status.PENDING:
            raise AccountRuleError("This transaction was already processed.")
        tx.status = Transaction.Status.REJECTED
        tx.reviewed_by, tx.reviewed_at, tx.staff_note = actor, timezone.now(), note[:255]
        tx.save()
        log("transaction_rejected", actor=actor, client=tx.client, account=tx.account, request=request, detail=f"#{tx.pk} {note}")
        return tx


def staff_post_transaction(account: TradingAccount, type_: str, amount: Decimal, *, method: str, reference: str,
                           note: str, actor, request=None, comment: str = "") -> Transaction:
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
    try:
        return execute_transaction(tx, actor=actor, note=note, request=request, comment=comment)
    except AccountRuleError as exc:
        # a rule refused it before MT5 was touched: do not leave it waiting in the approval queue
        tx.status, tx.mt5_error = Transaction.Status.FAILED, str(exc)[:255]
        tx.save(update_fields=["status", "mt5_error"])
        raise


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


# ---------------------------------------------------------------- checking the CRM against MT5

from mt5.manager_service import UserInfo  # noqa: E402


def compare_account(account: TradingAccount | None, info: UserInfo | None) -> list[dict]:
    """Field-by-field comparison of the CRM record and the MT5 record."""
    rows = []
    if account is None or info is None:
        return rows
    client = account.client
    checks = [
        ("Login", account.login, info.login),
        ("Group", account.group.name, info.group),
        ("Leverage", account.leverage, info.leverage),
        ("Name", client.full_name or client.user.username, info.name),
        ("Email", client.email, info.email),
        ("Balance", account.last_balance if account.last_balance is not None else "-", info.balance),
        ("Credit", account.last_credit if account.last_credit is not None else "-", info.credit),
    ]
    for label, crm, mt5 in checks:
        same = str(crm).strip().lower() == str(mt5).strip().lower()
        if label in ("Balance", "Credit") and crm != "-":
            same = abs(float(crm) - float(mt5)) < 0.005
        rows.append({"field": label, "crm": crm, "mt5": mt5, "same": same})
    return rows


def check_login(login: int) -> dict:
    """Ask MT5 for a login and line it up with the CRM."""
    out = {"login": login, "info": None, "account": None, "rows": [], "error": "", "server": ""}
    out["account"] = TradingAccount.objects.filter(login=login).select_related("client__user", "group").first()
    try:
        with get_manager_service() as svc:
            out["server"] = svc.server_name()
            out["info"] = svc.user_info(login)
    except ManagerServiceError as exc:
        out["error"] = str(exc)
        return out
    if out["account"] and out["info"]:
        out["rows"] = compare_account(out["account"], out["info"])
        acc = out["account"]
        acc.last_balance, acc.last_equity, acc.last_credit = out["info"].balance, out["info"].equity, out["info"].credit
        acc.last_synced_at = timezone.now()
        acc.save(update_fields=["last_balance", "last_equity", "last_credit", "last_synced_at"])
    return out


def group_logins(group_name: str) -> dict:
    """Every login MT5 has in a group, marked with whether the CRM knows it."""
    out = {"group": group_name, "users": [], "error": ""}
    try:
        with get_manager_service() as svc:
            users = svc.users_in_group(group_name)
    except ManagerServiceError as exc:
        out["error"] = str(exc)
        return out
    known = {a.login: a for a in TradingAccount.objects.filter(login__in=[u.login for u in users]).select_related("client__user")}
    out["users"] = [{"info": u, "account": known.get(u.login)} for u in sorted(users, key=lambda u: u.login)]
    return out


def reconcile_all(limit: int = 300) -> dict:
    """Check every CRM account against MT5 in one connection."""
    out = {"rows": [], "error": "", "ok": 0, "mismatch": 0, "missing": 0}
    accounts = list(TradingAccount.objects.select_related("client__user", "group").order_by("login")[:limit])
    try:
        with get_manager_service() as svc:
            for acc in accounts:
                if acc.backend != svc.backend:
                    out["rows"].append({"account": acc, "status": "other backend", "rows": []})
                    continue
                info = svc.user_info(acc.login)
                if info is None:
                    out["missing"] += 1
                    out["rows"].append({"account": acc, "status": "missing on MT5", "rows": []})
                    continue
                rows = compare_account(acc, info)
                core = [r for r in rows if r["field"] in ("Login", "Group", "Leverage")]
                status = "ok" if all(r["same"] for r in core) else "mismatch"
                out["ok" if status == "ok" else "mismatch"] += 1
                out["rows"].append({"account": acc, "status": status, "rows": rows, "info": info})
    except ManagerServiceError as exc:
        out["error"] = str(exc)
    return out


def attach_existing_login(client: Client, info: UserInfo, *, actor, request=None, backend: str | None = None) -> TradingAccount:
    """Record an account that already exists on MT5 (created in the Manager terminal) under a CRM client. No MT5 write."""
    from mt5.models import MT5Group

    if TradingAccount.objects.filter(login=info.login).exists():
        raise AccountRuleError(f"Login {info.login} is already attached to a client.")
    group = MT5Group.objects.filter(name=info.group).first()
    if group is None:
        raise AccountRuleError(f"Group {info.group} is not in the CRM yet. Run a live sync first.")
    mapping = getattr(group, "mapping", None)
    kind = TradingAccount.Kind.DEMO if (mapping and mapping.kind == "demo") else TradingAccount.Kind.LIVE
    if backend is None:
        with get_manager_service() as svc:
            backend = svc.backend
    account = TradingAccount.objects.create(
        client=client, login=info.login, group=group, product=mapping.product if mapping else None, kind=kind, attached_existing=True,
        leverage=info.leverage or 100, currency=group.currency or "USD", created_by=actor, backend=backend,
        last_balance=info.balance, last_equity=info.equity, last_credit=info.credit, last_synced_at=timezone.now())
    log("account_attached", actor=actor, client=client, account=account, request=request,
        detail=f"existing MT5 login {info.login} in {info.group} attached")
    return account
