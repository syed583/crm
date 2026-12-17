"""The account desk: Owner and Finance work on any login on the MT5 server, whether or not it belongs to a CRM client.

Money movements need a reference, can never take more than is there, and are each recorded. For a CRM client's account
they go through the normal transaction records; for any other login they are kept in ServerOperation.
"""

from __future__ import annotations

import secrets
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.shortcuts import redirect, render

from core.parsing import safe_int
from core.decorators import money_role_required
from mt5.manager_service import (DEAL_BALANCE, DEAL_BONUS, DEAL_CREDIT, ManagerServiceError, get_manager_service)
from mt5.models import MAX_LEVERAGE, LeverageOption

from . import history
from .models import ServerOperation, TradingAccount, Transaction, log
from .services import AccountRuleError, staff_post_transaction

# what the form offers: label, CRM transaction type, MT5 deal type, +1 puts money in / -1 takes it out
ACTIONS = {
    "add_balance": ("Add balance", Transaction.Type.DEPOSIT, DEAL_BALANCE, 1),
    "remove_balance": ("Remove balance", Transaction.Type.WITHDRAWAL, DEAL_BALANCE, -1),
    "add_credit": ("Add credit", Transaction.Type.CREDIT_IN, DEAL_CREDIT, 1),
    "remove_credit": ("Remove credit", Transaction.Type.CREDIT_OUT, DEAL_CREDIT, -1),
    "add_bonus": ("Add bonus", Transaction.Type.BONUS, DEAL_BONUS, 1),
}
METHODS = [m for m in Transaction.Method.choices]
NONCE = "desk_nonce"


def move_money(login: int, action: str, amount: Decimal, *, reference: str, note: str, method: str, actor, request=None,
               comment: str = "", record: str = "", a_pct: Decimal | None = None, c_pct: Decimal | None = None) -> str:
    """Do one movement and return a sentence saying what happened.

    comment replaces the comment written on the MT5 deal. record keeps a ServerOperation row under that action name for every movement, a
    CRM client's too; it is saved before MT5 is asked, so a movement cut off half way still leaves a trace.
    With record, the row also keeps a_pct and the account's balance before and after."""
    if action not in ACTIONS:
        raise AccountRuleError("Choose what to do.")
    label, tx_type, deal_type, sign = ACTIONS[action]
    if amount <= 0:
        raise AccountRuleError("The amount must be more than zero.")
    reference = reference.strip()
    if not reference:
        raise AccountRuleError("Write a reference: it is saved with the movement so it can be traced later.")
    account = TradingAccount.objects.filter(login=login, status="active").select_related("client").first()
    with get_manager_service() as svc:
        if account is not None and account.backend != svc.backend:
            account = None
        if svc.user_info(login) is None:
            raise AccountRuleError(f"The MT5 server has no account {login}.")
        state = svc.account_state(login)
    if action == "remove_balance":
        free = Decimal(str(round(max(min(state.balance, state.margin_free), 0), 2)))
        if amount > free:
            raise AccountRuleError(f"Only {free} can be taken out now (balance {state.balance:.2f}, free margin {state.margin_free:.2f}).")
    if action == "remove_credit" and amount > Decimal(str(round(state.credit, 2))):
        raise AccountRuleError(f"The account holds only {state.credit:.2f} of credit.")
    op = ServerOperation(login=login, action=record or action, amount=amount, reference=reference[:120], note=note[:255], actor=actor)
    if record:
        op.ok, op.error = False, "Started, no answer recorded: check MT5 before doing it again."
        op.a_pct, op.c_pct, op.balance_before = a_pct, c_pct, Decimal(str(round(state.balance, 2)))
        op.save()
    if account is not None:
        try:
            tx = staff_post_transaction(account, tx_type, amount, method=method if method in dict(METHODS) else "internal",
                                        reference=reference, note=note, actor=actor, request=request, comment=comment)
        except (ManagerServiceError, AccountRuleError) as exc:
            if record:
                op.error = str(exc)[:255]
                op.save()
            raise
        if record:
            op.ok, op.error, op.ticket = True, "", tx.mt5_deal
            op.balance_after = _balance(login)
            op.save()
        return f"{label} of {amount} {tx.currency} done on {login} (MT5 deal {tx.mt5_deal})."
    try:
        with get_manager_service() as svc:
            op.ticket = svc.balance_operation(login, float(amount) * sign, deal_type, (comment or f"CRM {reference}")[:31]) or None
    except ManagerServiceError as exc:
        op.ok, op.error = False, str(exc)[:255]
        op.save()
        log("mt5_operation_failed", actor=actor, request=request, detail=f"{login} {action} {amount}: {exc}")
        raise
    op.ok, op.error = True, ""
    if record:
        op.balance_after = _balance(login)
    op.save()
    log("mt5_operation", actor=actor, request=request, detail=f"{login} {action} {amount} ref {reference} deal {op.ticket}")
    return f"{label} of {amount} done on {login} (MT5 deal {op.ticket})."


def _balance(login: int) -> Decimal | None:
    """The balance just after a movement; None when it cannot be read (the money has moved: that must not look like a failure)."""
    try:
        with get_manager_service() as svc:
            return Decimal(str(round(svc.account_state(login).balance, 2)))
    except ManagerServiceError:
        return None


def _amount(text: str) -> Decimal:
    try:
        value = Decimal(str(text).replace(",", "").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise AccountRuleError("Write the amount as a number.")
    if not value.is_finite() or value > Decimal("100000000"):
        raise AccountRuleError("Check the amount.")
    return value


@money_role_required
def account_desk(request, login: int):
    if request.method == "POST":
        back = redirect("account_desk", login=login)
        # one form, one movement: a double click or a page refresh never repeats it
        if not request.POST.get("nonce") or request.POST.get("nonce") != request.session.pop(NONCE, None):
            messages.error(request, "That form was already sent or is out of date. Nothing was done; check the history and try again.")
            return back
        try:
            if request.POST.get("do") == "money":
                messages.success(request, move_money(login, request.POST.get("action", ""), _amount(request.POST.get("amount", "")),
                                                     reference=request.POST.get("reference", ""), note=request.POST.get("note", ""),
                                                     method=request.POST.get("method", "internal"), actor=request.user, request=request))
            elif request.POST.get("do") == "edit":
                leverage = safe_int(request.POST.get("leverage"), 0, 0)
                allowed = set(LeverageOption.objects.filter(active=True, value__lte=MAX_LEVERAGE).values_list("value", flat=True))
                with get_manager_service() as svc:
                    info = svc.user_info(login)
                    if info is None:
                        raise AccountRuleError("The MT5 server has no such account.")
                    if leverage != info.leverage and leverage not in allowed:
                        raise AccountRuleError("Choose a leverage from your leverage options.")
                    new = {k: request.POST.get(k, "").strip() for k in ("name", "email", "phone", "country")}
                    if not new["name"]:
                        raise AccountRuleError("The name cannot be empty.")
                    changed = [k for k, v in new.items() if v != getattr(info, k)] + (["leverage"] if leverage != info.leverage else [])
                    if changed:
                        svc.update_user(login, leverage=leverage, **new)
                        TradingAccount.objects.filter(login=login).update(leverage=leverage)
                        log("mt5_account_edited", actor=request.user, request=request, detail=f"{login}: {', '.join(changed)}")
                messages.success(request, "Account updated on MT5." if changed else "Nothing was different.")
        except (AccountRuleError, ValueError) as exc:
            messages.error(request, str(exc))
        except ManagerServiceError as exc:
            messages.error(request, f"MT5 refused it: {exc}")
        return back

    ctx = {"login": login, "error": "", "info": None, "positions": [], "deals": [], "actions": [(k, v[0]) for k, v in ACTIONS.items()],
           "methods": METHODS, "account": TradingAccount.objects.filter(login=login).select_related("client__user", "product").first(),
           "operations": ServerOperation.objects.filter(login=login).select_related("actor")[:20]}
    try:
        with get_manager_service() as svc:
            ctx["info"] = svc.user_info(login)
            if ctx["info"] is not None:
                ctx["state"] = svc.account_state(login)
                ctx["positions"] = svc.positions(login)
    except ManagerServiceError as exc:
        ctx["error"] = str(exc)
    ctx.update(history.context(request, login))
    if request.GET.get("csv") in ("money", "trades") and ctx["history"]:
        return history.csv_response(request, login, ctx["history"])
    ctx["leverages"] = sorted(set(LeverageOption.objects.filter(active=True, value__lte=MAX_LEVERAGE).values_list("value", flat=True))
                              | ({ctx["info"].leverage} if ctx["info"] else set()))
    request.session[NONCE] = ctx["nonce"] = secrets.token_urlsafe(16)
    return render(request, "staff/account_desk.html", ctx)
