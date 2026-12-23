"""IB rules: the IB tree, rates that may only shrink downwards, differential commissions, reversals, payouts."""

from __future__ import annotations

import hashlib
import secrets
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import models, transaction as db_tx
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction, log
from clients.services import AccountRuleError, staff_post_transaction
from mt5.instruments import rebate_lots, standard_sizes
from mt5.manager_service import ManagerServiceError, get_manager_service

from .rules import check_move, guarded
from .models import (IBAssignment, IBCommission, IBInvitation, IBParentLink, IBPayout, IBPlan, IBPlanRate, IBProfile, IBProof, IBSpreadOption, IBTypeRate,
                     plan_rate)

MAX_PROOFS = 8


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


def apply_for_ib(client: Client, *, website: str = "", notes: str = "", previous_broker: str = "", previous_clients: int = 0,
                 trading_years: int = 0, ib_since=None, monthly_lots=0, request=None) -> IBProfile:
    ib, created = IBProfile.objects.get_or_create(client=client, defaults={"code": IBProfile.new_code(), "website": website[:200], "notes": notes[:255],
                                                                          "previous_broker": previous_broker[:120], "previous_clients": previous_clients,
                                                                          "trading_years": trading_years, "ib_since": ib_since, "monthly_lots": monthly_lots})
    if created:
        log("ib_applied", actor=client.user, client=client, request=request, detail=ib.code)
    return ib


def approve_ib(ib: IBProfile, *, plan: IBPlan | None, payout_account: TradingAccount | None, actor, request=None) -> IBProfile:
    if ib.parent_id and ib.parent.status != IBProfile.Status.ACTIVE:
        raise AccountRuleError("The IB above this one is not active yet.")
    if ib.parent_id:
        plan = None                       # a sub-IB keeps the rates their parent gave
    if payout_account is not None and payout_account.client_id != ib.client_id:
        raise AccountRuleError("The payout account must belong to the IB.")
    ib.status, ib.plan, ib.payout_account = IBProfile.Status.ACTIVE, plan or ib.plan, payout_account or ib.payout_account
    ib.approved_at, ib.approved_by, ib.reject_reason = timezone.now(), actor, ""
    with guarded():
        ib.save()
    log("ib_approved", actor=actor, client=ib.client, request=request, detail=f"{ib.code} plan={ib.plan} payout={ib.payout_account}")
    return ib


def attribute_referral(client: Client, code: str) -> IBProfile | None:
    """Link a new client to the IB whose code they registered with (self-referral is ignored)."""
    ib = IBProfile.objects.filter(code=(code or "").strip().upper(), status=IBProfile.Status.ACTIVE).first()
    if ib is None or ib.client_id == client.pk or client.referred_by_id:
        return None
    assign_client(client, ib, actor=None, source="referral", effective_from=client.created_at)
    log("referral_attributed", client=client, detail=f"IB {ib.code}")
    return ib


def record_deposit_commission(deposit: Transaction) -> IBCommission | None:
    """A completed deposit by a referred client earns the IB plan's deposit share."""
    ib = ib_for_client_at(deposit.client, timezone.now())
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
    out["commissions"] += 1


def set_spread(ib: IBProfile, option: IBSpreadOption | None, *, actor, request=None) -> IBProfile:
    if option is not None and not option.active:
        raise AccountRuleError("That spread option is not available.")
    if option is not None and ib.parent_id:              # a sub-IB's markup stays within its parent's, for every family
        from mt5.markup import FAMILIES
        check_markup(ib.parent, {f: option.markup_points for f in FAMILIES})
    with guarded(hide=True):                 # a partner can pick this: the check never shows them the company's figures
        ib.spread_option = option
        ib.save(update_fields=["spread_option"])
    log("ib_spread_set", actor=actor, client=ib.client, request=request, detail=f"{ib.code}: {option.name if option else 'broker default'}")
    return ib


def ib_target_group(ib: IBProfile):
    """The MT5 group this IB's clients' live accounts belong in: the IB's own group when it has one, else the group of the
    spread the IB chose. None when there is neither (the clients keep the broker's normal groups)."""
    own = getattr(ib, "mt5_group", None)
    if own is not None and own.present_in_last_import:
        return own
    option = ib.spread_option
    if option is not None and option.active:
        return option.group
    return None


def place_accounts(ib: IBProfile, *, clients=None, actor=None, request=None) -> dict:
    """Move the live accounts of this IB's clients (or of the given clients) into the IB's group.

    An account with open positions or pending orders cannot be moved (MT5's rule): it is 'waiting', and the five-minute job
    moves it once its trades are closed. An account in another currency than the group is not moved ('failed', with why).
    Returns the logins moved, waiting and not moved, and the group."""
    from mt5.group_admin import GroupRuleError, move_account
    from mt5.manager_service import ManagerServiceError
    out = {"moved": [], "waiting": [], "failed": [], "group": None}
    target = ib_target_group(ib) if ib.status == IBProfile.Status.ACTIVE else None
    if target is None:
        return out
    out["group"] = target
    live = TradingAccount.objects.filter(kind=TradingAccount.Kind.LIVE, status=TradingAccount.Status.ACTIVE).exclude(group=target)
    live = live.filter(client__in=clients) if clients is not None else live.filter(client__referred_by=ib)
    for account in live.select_related("group"):
        if (account.group.currency or "USD") != (target.currency or "USD"):
            out["failed"].append((account.login, f"the account is in {account.group.currency}, the group in {target.currency}"))
            continue
        try:
            move_account(account.login, target, actor=actor, request=request)
        except GroupRuleError as exc:
            (out["waiting"] if "open position" in str(exc) else out["failed"]).append((account.login, str(exc)))
        except ManagerServiceError as exc:
            out["failed"].append((account.login, str(exc)))
        else:
            out["moved"].append(account.login)
    if out["moved"]:
        log("ib_accounts_placed", actor=actor, client=ib.client, request=request,
            detail=f"{ib.code}: {len(out['moved'])} account(s) moved to {target.name}"[:250])
    return out


def apply_spread_to_accounts(ib: IBProfile, *, actor=None, request=None) -> dict:
    """After the IB changes spread: all their clients' live accounts move to it (kept under this name for older callers)."""
    return place_accounts(ib, actor=actor, request=request)


def markup_cap(ib: IBProfile) -> dict[str, int]:
    """The markup in points per family this IB has, which is the most a sub-IB under it may get: the IB's own group's
    markup, else the spread group it chose (one markup for every family), else none."""
    from mt5.markup import FAMILIES
    if ib.mt5_group_id:
        return {f: int(ib.markup.get(f, 0) or 0) for f in FAMILIES}
    if ib.spread_option_id and ib.spread_option.active:
        return {f: ib.spread_option.markup_points for f in FAMILIES}
    return {f: 0 for f in FAMILIES}


def check_markup(ib_parent: IBProfile | None, markups: dict[str, int]) -> None:
    """Markup offered under a parent may not be higher than the parent's, family by family."""
    from mt5.markup import MarkupError, check_against_parent
    if ib_parent is None:
        return
    try:
        check_against_parent(markups, markup_cap(ib_parent), ib_parent.code)
    except MarkupError as exc:
        raise AccountRuleError(str(exc))


def _set_group_markup(group_name: str, markups: dict[str, int]) -> None:
    """Put the markup per family on the group's symbol settings on MT5 and read it back."""
    from mt5.admin_service import get_admin_service
    from mt5.markup import MarkupError, plan
    with get_admin_service() as adm:
        entries = adm.symbol_entries(group_name)
        try:
            wanted = plan(entries, adm.symbol_paths(), markups)
        except MarkupError as exc:
            raise AccountRuleError(str(exc))
        adm.set_entry_markups(group_name, wanted)
        got = dict(adm.symbol_entries(group_name))
    if any(got.get(path) != points for path, points in wanted.items()):
        raise AccountRuleError(f"MT5 did not keep the markup on {group_name}. Check the group in MT5 Administrator.")


def create_ib_group(ib: IBProfile, *, name: str, template: str, markups: dict[str, int], actor, request=None):
    """Make the IB's own MT5 group: a copy of `template` (for a sub-IB, its parent's own group) with the markup per family,
    checked against the parent first. Then the IB's clients' live accounts move into it."""
    from mt5.admin_service import get_admin_service
    from mt5.group_admin import GroupRuleError, create_group
    from mt5.markup import MarkupError, plan
    from mt5.models import GroupMapping
    if ib.status != IBProfile.Status.ACTIVE:
        raise AccountRuleError("Activate the IB first.")
    if ib.mt5_group_id:
        raise AccountRuleError(f"{ib.code} already has its group {ib.mt5_group.name}.")
    check_markup(ib.parent, markups)
    if ib.parent_id and ib.parent.mt5_group_id and template != ib.parent.mt5_group.name:
        raise AccountRuleError(f"A sub-IB's group is copied from its parent's group, {ib.parent.mt5_group.name}.")
    with get_admin_service() as adm:                     # check the markup can be placed before anything is created
        try:
            plan(adm.symbol_entries(template), adm.symbol_paths(), markups)
        except MarkupError as exc:
            raise AccountRuleError(str(exc))
    try:
        group = create_group(name, template, actor=actor, request=request)
    except GroupRuleError as exc:
        raise AccountRuleError(str(exc))
    _set_group_markup(group.name, markups)
    GroupMapping.objects.filter(group=group).update(kind="live", open_for_new_accounts=False)   # only this IB's clients go there
    ib.mt5_group, ib.markup = group, markups
    ib.save(update_fields=["mt5_group", "markup"])
    log("ib_group_created", actor=actor, client=ib.client, request=request,
        detail=f"{ib.code}: {group.name} from {template}, markup {markups or 'none'}"[:250])
    return group, place_accounts(ib, actor=actor, request=request)


def change_ib_markup(ib: IBProfile, markups: dict[str, int], *, actor, request=None) -> None:
    """New markup per family on the IB's own group: not above the parent's, and not below what a sub-IB under it already has."""
    from mt5.markup import FAMILIES
    if not ib.mt5_group_id:
        raise AccountRuleError("This IB has no group of its own yet.")
    check_markup(ib.parent, markups)
    for child in ib.children.filter(mt5_group__isnull=False):
        low = [f for f in FAMILIES if int(child.markup.get(f, 0) or 0) > markups.get(f, 0)]
        if low:
            raise AccountRuleError(f"Sub-IB {child.code} has more markup on {', '.join(low)} than this. Lower {child.code}'s markup first.")
    _set_group_markup(ib.mt5_group.name, markups)
    before = ib.markup
    ib.markup = markups
    ib.save(update_fields=["markup"])
    log("ib_markup_changed", actor=actor, client=ib.client, request=request, detail=f"{ib.code}: {before} -> {markups}"[:250])


def placed_message(r: dict) -> str:
    """One sentence for staff or the partner about what place_accounts did."""
    if r["group"] is None:
        return "This partner has no group yet, so the client's accounts stay where they are."
    parts = []
    if r["moved"]:
        parts.append(f"{len(r['moved'])} live account(s) moved into {r['group'].name}.")
    if r["waiting"]:
        parts.append(f"{len(r['waiting'])} have open trades and will move automatically once those trades are closed.")
    if r["failed"]:
        parts.append(f"{len(r['failed'])} could not be moved: " + "; ".join(f"{login}: {why}" for login, why in r["failed"][:3]) + ".")
    return " ".join(parts) or f"The live accounts are already in {r['group'].name}."


def apply_all_spreads() -> str:
    """The five-minute job: accounts that waited for their trades to close move to their IB's group now."""
    moved = waiting = 0
    for ib in IBProfile.objects.filter(status="active").select_related("spread_option__group", "client"):
        if ib_target_group(ib) is None:
            continue
        r = place_accounts(ib)
        moved += len(r["moved"]); waiting += len(r["waiting"])
    return f"{moved} account(s) moved to their partner's group, {waiting} waiting for open trades to close"


def _when(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.timezone.utc) if ts else timezone.now()


def ib_for_client_at(client: Client, when) -> IBProfile | None:
    """The IB this client belonged to at that moment."""
    if not client.ib_assignments.exists():
        return client.referred_by
    row = (client.ib_assignments.filter(effective_from__lte=when).filter(models.Q(effective_to__isnull=True) | models.Q(effective_to__gt=when))
           .select_related("ib__plan").order_by("-effective_from").first())
    return row.ib if row else None


def parent_at(ib: IBProfile, when) -> IBProfile | None:
    if not ib.parent_links.exists():
        return ib.parent
    row = (ib.parent_links.filter(effective_from__lte=when).filter(models.Q(effective_to__isnull=True) | models.Q(effective_to__gt=when))
           .select_related("parent__plan").order_by("-effective_from").first())
    return row.parent if row else None


def chain_at(ib: IBProfile, when) -> list[IBProfile]:
    """The IB, then each IB above it as they were at that moment, up to the depth limit."""
    out, node, seen = [], ib, set()
    while node is not None and node.pk not in seen and len(out) < max_depth():
        out.append(node)
        seen.add(node.pk)
        node = parent_at(node, when)
    return out


def type_rate(ib: IBProfile, mapping_id: int | None) -> Decimal | None:
    """The USD per lot this IB earns on accounts of one account type, or None when no figure was set for that type (the rule's symbol rates apply)."""
    if mapping_id is None:
        return None
    row = next((r for r in ib.type_rates.all() if r.mapping_id == mapping_id), None)
    return row.per_lot if row else None


def account_type_of(acc: TradingAccount) -> int | None:
    """The account type (group mapping id) of an account, from its MT5 group."""
    from mt5.models import GroupMapping
    return GroupMapping.objects.filter(group_id=acc.group_id).values_list("pk", flat=True).first() if acc.group_id else None


def differential_credits(chain: list[IBProfile], symbol: str, lots: Decimal, mapping_id: int | None = None) -> list[tuple[IBProfile, Decimal, int]]:
    """Who earns what on `lots` of a symbol, as (IB, USD, level). The IB nearest the client earns their own full rate;
    each IB above earns the difference between their rate and the rate of the IB below. Rates are first capped from
    the top down, so the credits can never add up to more than the top IB's rate."""
    rates = []
    for ib in chain:
        own = type_rate(ib, mapping_id)
        rates.append(own if own is not None else plan_rate(ib.plan, symbol))      # a figure set for the account type beats the rule's symbol rate
    for i in range(len(rates) - 2, -1, -1):
        rates[i] = min(rates[i], rates[i + 1])
    out = []
    for i, ib in enumerate(chain):
        share = rates[i] - (rates[i - 1] if i else Decimal("0"))
        amount = (lots * share).quantize(Decimal("0.01"))
        if amount > 0 and ib.status == IBProfile.Status.ACTIVE:
            out.append((ib, amount, i + 1))
    return out


def _credit_deal(acc: TradingAccount, d, ib: IBProfile, lots: Decimal, when, mapping_id: int | None = None) -> int:
    """Record every credit for one closed deal, once. Returns how many were new."""
    made, first = 0, None
    for owner, amount, level in differential_credits(chain_at(ib, when), d.symbol, lots, mapping_id):
        ref = f"deal:{d.ticket}" if level == 1 else f"deal:{d.ticket}:D:{owner.pk}"
        if IBCommission.objects.filter(reference=ref).exists():
            continue
        c = IBCommission.objects.create(ib=owner, source_client=acc.client, source_account=acc, reference=ref, lots=lots, amount=amount, symbol=d.symbol,
                                        kind=IBCommission.Kind.LOT if level == 1 else IBCommission.Kind.OVERRIDE, level=level, earned_at=when,
                                        source_commission=first)
        first = first or c
        made += 1
    return made


def scan_lot_commissions(days: int = 2) -> dict:
    """Read closed trades of IB clients' live accounts from MT5 and record commissions once per deal."""
    out = {"ibs": 0, "accounts": 0, "deals": 0, "commissions": 0, "error": ""}
    now = int(time.time())
    frm = now - days * 86400
    clients = Client.objects.filter(models.Q(ib_assignments__isnull=False) | models.Q(referred_by__isnull=False)).distinct()
    out["ibs"] = IBProfile.objects.filter(status=IBProfile.Status.ACTIVE).count()
    spreads = {o.group_id: o for o in IBSpreadOption.objects.filter(usd_per_lot__gt=0)}
    try:
        with get_manager_service() as svc:
            contracts = svc.contract_sizes() if clients.exists() else {}
            standard = standard_sizes(contracts)
            for acc in TradingAccount.objects.filter(client__in=clients, kind=TradingAccount.Kind.LIVE, backend=svc.backend).select_related("client"):
                out["accounts"] += 1
                mapping_id = account_type_of(acc)
                for d in svc.deals(acc.login, frm, now + 86400):
                    if d.action not in (0, 1) or d.entry not in (1, 2, 3) or d.volume_lots <= 0:
                        continue
                    when = _when(d.time)
                    ib = ib_for_client_at(acc.client, when)
                    if ib is None:
                        continue
                    out["deals"] += 1
                    _record_spread(ib, acc, d, spreads, out)
                    lots = Decimal(str(round(rebate_lots(d.symbol, d.volume_lots, contracts.get(d.symbol), standard), 4)))
                    out["commissions"] += _credit_deal(acc, d, ib, lots, when, mapping_id)
    except ManagerServiceError as exc:
        out["error"] = str(exc)
    return out


# ---------------------------------------------------------------- the tree

def max_depth() -> int:
    from core.models import Setting
    from core.parsing import safe_int
    return max(safe_int(Setting.get("ib_max_depth"), 5, 1), 1)


def subtree_height(ib: IBProfile) -> int:
    """How many levels there are below this IB (0 for none)."""
    return max((d.depth - ib.depth for d in ib.descendants()), default=0)


def check_parent(child: IBProfile | None, parent: IBProfile) -> None:
    """Refuse a parent that would make a loop or a tree deeper than allowed."""
    if parent.status != IBProfile.Status.ACTIVE:
        raise AccountRuleError("That IB is not active.")
    if child is not None:
        if parent.pk == child.pk or child.pk in {n.pk for n in parent.chain_up()}:
            raise AccountRuleError("An IB cannot be placed under itself or under one of its own sub-IBs.")
    below = (subtree_height(child) + 1) if child is not None else 1
    if parent.depth + below > max_depth():
        raise AccountRuleError(f"The tree can be at most {max_depth()} levels deep.")


def set_parent(ib: IBProfile, parent: IBProfile | None, *, actor, effective_from=None, request=None) -> IBProfile:
    """Staff move an IB (and everything under it) below another IB. Earlier trades keep the old path."""
    if parent is not None:
        check_parent(ib, parent)
        check_move(ib, parent)                  # the IB's rates may not be above the new parent's
    when = effective_from or timezone.now()
    with guarded(), db_tx.atomic():
        ib.parent_links.filter(effective_to__isnull=True).update(effective_to=when)
        IBParentLink.objects.create(ib=ib, parent=parent, effective_from=when)
        ib.parent = parent
        ib.save(update_fields=["parent"])
    log("ib_moved", actor=actor, client=ib.client, request=request, detail=f"{ib.code} now under {parent.code if parent else 'the top'} from {when:%Y-%m-%d %H:%M}")
    return ib


def assign_client(client: Client, ib: IBProfile, *, actor, effective_from=None, source: str = "staff", request=None) -> IBAssignment:
    """Put a client under an IB from a date. The earlier assignment ends there, so earlier trades keep their IB."""
    if ib.status != IBProfile.Status.ACTIVE:
        raise AccountRuleError("The IB must be active.")
    if ib.client_id == client.pk:
        raise AccountRuleError("An IB cannot be their own client.")
    when = (effective_from or timezone.now()).replace(microsecond=0)      # MT5 times are whole seconds
    with db_tx.atomic():
        client.ib_assignments.filter(effective_to__isnull=True).update(effective_to=when)
        row = IBAssignment.objects.create(client=client, ib=ib, effective_from=when, source=source, created_by=actor)
        client.referred_by = ib
        client.save(update_fields=["referred_by"])
    if source != "referral":
        log("ib_client_assigned", actor=actor, client=client, request=request, detail=f"{ib.code} from {when:%Y-%m-%d %H:%M}")
    # the client's live accounts go into this IB's group (a new sign-up has none yet)
    row.placed = place_accounts(ib, clients=[client], actor=actor, request=request)
    return row


# ---------------------------------------------------------------- rates that only shrink downwards

def categories() -> list[tuple[str, str]]:
    from mt5.instruments import CATEGORIES
    return list(CATEGORIES)


def _sample_symbols() -> list[str]:
    """Symbols to compare two rate cards on: every symbol on the server when it can be read, else one per family."""
    from django.core.cache import cache
    names = cache.get("ib.symbols")
    if names is None:
        try:
            with get_manager_service() as svc:
                names = sorted(svc.contract_sizes())
        except ManagerServiceError:
            names = []
        names = names or ["EURUSD", "XAUUSD", "XAGUSD", "US30", "USOIL", "BTCUSD", "AAPL"]
        cache.set("ib.symbols", names, 600)
    return names


def parse_rates(raw: dict) -> dict[str, Decimal]:
    """{"base": "5", "@gold": "8"}: blanks mean 'same as the base'. Raises on anything that is not a sensible amount."""
    out = {}
    for key, value in raw.items():
        text = str(value or "").strip()
        if not text:
            continue
        try:
            number = Decimal(text).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise AccountRuleError(f"{text!r} is not an amount.")
        if not number.is_finite() or number < 0 or number > Decimal("100000"):
            raise AccountRuleError("Rates must be between 0 and 100000 USD per lot.")
        out[key] = number
    if "base" not in out:
        raise AccountRuleError("Give the base rate per lot.")
    return out


def check_rates(parent_plan: IBPlan | None, rates: dict[str, Decimal]) -> None:
    """The rates may not be higher than the parent's, for any symbol."""
    base = rates["base"]
    kinds = {k for k in rates if k != "base"}
    from mt5.instruments import category

    def child_rate(symbol):
        return rates.get("@" + category(symbol), base)

    if kinds - {"@" + key for key, _ in categories()}:
        raise AccountRuleError("Unknown symbol group in the rates.")
    for symbol in _sample_symbols():
        cap = plan_rate(parent_plan, symbol)
        if child_rate(symbol) > cap:
            raise AccountRuleError(f"{symbol} would pay {child_rate(symbol)} USD per lot but the parent's rate is {cap}. "
                                   "A sub-IB's rate cannot be above the rate of the IB above.")


def make_private_plan(owner: IBProfile, rates: dict[str, Decimal]) -> IBPlan:
    plan = IBPlan.objects.create(name=f"Sub-IB {owner.code}", per_lot=rates["base"], owner_ib=owner, auto_payout=True)
    for key, value in rates.items():
        if key != "base":
            IBPlanRate.objects.create(plan=plan, symbol_mask=key, per_lot=value)
    return plan


def subtree_over_cap(plan: IBPlan) -> list[str]:
    """After the Owner changes a plan: which sub-IBs below IBs on it now have a rate above their parent's."""
    problems = []
    for ib in IBProfile.objects.filter(plan=plan):
        for child in ib.descendants():
            parent_plan = child.parent.plan if child.parent else None
            if child.plan is None or parent_plan is None:
                continue
            for symbol in _sample_symbols():
                if plan_rate(child.plan, symbol) > plan_rate(parent_plan, symbol):
                    problems.append(f"{child.code} under {child.parent.code}")
                    break
    return sorted(set(problems))


# ---------------------------------------------------------------- invitations

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invite_sub_ib(parent: IBProfile, *, name: str, email: str, country: str, rates: dict, created_by, markups: dict | None = None) -> tuple[IBInvitation, str]:
    """A parent IB invites a sub-IB with their rates. Returns the invitation and the secret link token (shown once)."""
    if parent.status != IBProfile.Status.ACTIVE:
        raise AccountRuleError("Your partner account is not active.")
    if not parent.can_invite:
        raise AccountRuleError("You are not allowed to invite sub-IBs. Ask our team.")
    if parent.depth + 1 > max_depth():
        raise AccountRuleError(f"The tree can be at most {max_depth()} levels deep.")
    if not (name or "").strip():
        raise AccountRuleError("Give the person's name.")
    parsed = parse_rates(rates)
    check_rates(parent.plan, parsed)                     # the rebate in USD per lot: not above the parent's
    markups = markups or {}
    check_markup(parent, markups)                        # the spread markup in points: not above the parent's either
    token = secrets.token_urlsafe(24)
    inv = IBInvitation.objects.create(parent=parent, name=name.strip()[:120], email=(email or "").strip()[:254], country=(country or "").strip()[:60],
                                      rates={k: str(v) for k, v in parsed.items()}, markups=markups, token_hash=_hash(token),
                                      expires_at=timezone.now() + timezone.timedelta(days=14), created_by=created_by)
    log("ib_invited", actor=created_by, client=parent.client, detail=f"{parent.code} invited {inv.name}")
    return inv, token


def reissue_invitation(inv: IBInvitation, *, actor) -> str:
    """A fresh link for an invitation that is still waiting; the old link stops working. Only a hash of the link is kept, so a link that was lost
    cannot be shown again: this makes a new one (valid 14 days from now). Returns the secret token, shown once."""
    if inv.status != IBInvitation.Status.OPEN:
        raise AccountRuleError("Only a waiting invitation can get a new link.")
    token = secrets.token_urlsafe(24)
    inv.token_hash = _hash(token)
    inv.expires_at = timezone.now() + timezone.timedelta(days=14)
    inv.save(update_fields=["token_hash", "expires_at"])
    log("ib_invitation_relinked", actor=actor, client=inv.parent.client, detail=f"{inv.parent.code} new link for {inv.name}")
    return token


def invitation_for(token: str) -> IBInvitation | None:
    return IBInvitation.objects.filter(token_hash=_hash(token or "")).select_related("parent__client__user", "parent__plan").first()


def accept_invitation(inv: IBInvitation, client: Client) -> IBProfile:
    """The invited person becomes a sub-IB waiting for our approval, with the rates they were offered."""
    if not inv.usable:
        raise AccountRuleError("This invitation is no longer valid.")
    if IBProfile.objects.filter(client=client).exists():
        raise AccountRuleError("You already have a partner application.")
    parent = inv.parent
    check_parent(None, parent)
    rates = parse_rates(inv.rates)
    check_rates(parent.plan, rates)
    markups = {k: int(v) for k, v in (inv.markups or {}).items()}
    check_markup(parent, markups)                        # the parent may have lowered theirs since the invitation
    with db_tx.atomic():
        ib = IBProfile.objects.create(client=client, code=IBProfile.new_code(), parent=parent, previous_broker="", notes=f"Invited by {parent.code}",
                                      markup=markups)
        ib.plan = make_private_plan(ib, rates)
        ib.save(update_fields=["plan"])
        IBParentLink.objects.create(ib=ib, parent=parent, effective_from=timezone.now())
        inv.status, inv.accepted_by = IBInvitation.Status.ACCEPTED, ib
        inv.save(update_fields=["status", "accepted_by"])
    log("ib_invitation_accepted", actor=client.user, client=client, detail=f"{ib.code} under {parent.code}")
    return ib


# ---------------------------------------------------------------- IB link, approval by the IB above, give-down per account type

def apply_under(client: Client, parent: IBProfile, *, request=None) -> IBProfile:
    """A person who signed up with an IB's own IB link becomes a sub-IB waiting for that IB's decision."""
    if parent.status != IBProfile.Status.ACTIVE or not parent.can_invite:
        raise AccountRuleError("This IB link is not active.")
    if IBProfile.objects.filter(client=client).exists():
        raise AccountRuleError("You already have a partner application.")
    check_parent(None, parent)
    with db_tx.atomic():
        ib = IBProfile.objects.create(client=client, code=IBProfile.new_code(), parent=parent, notes=f"Joined with the IB link of {parent.code}")
        IBParentLink.objects.create(ib=ib, parent=parent, effective_from=timezone.now())
    log("ib_applied_under", actor=client.user, client=client, request=request, detail=f"{ib.code} under {parent.code}")
    return ib


def parent_decide(parent: IBProfile, child: IBProfile, *, approve: bool, reason: str = "", actor, request=None) -> IBProfile:
    """The IB above a waiting sub-IB approves or turns them down. Approving gives them a rule with nothing on it: they earn only on the account types
    the IB above gives them rates for."""
    if child.parent_id != parent.pk:
        raise AccountRuleError("This is not one of your sub-IBs.")
    if parent.status != IBProfile.Status.ACTIVE:
        raise AccountRuleError("Your partner account is not active.")
    if child.status != IBProfile.Status.PENDING:
        raise AccountRuleError("This request is already decided.")
    if not approve:
        return reject_ib(child, reason=reason, actor=actor, request=request)
    with db_tx.atomic():
        if child.plan_id is None:
            child.plan = make_private_plan(child, {"base": Decimal("0")})
            child.save(update_fields=["plan"])
        approve_ib(child, plan=None, payout_account=None, actor=actor, request=request)
    log("ib_approved_by_parent", actor=actor, client=child.client, request=request, detail=f"{child.code} approved by {parent.code}")
    return child


def my_account_types(ib: IBProfile):
    """The account types this IB may give down: the ones the company ticked for them; none ticked = every live type that is open for new accounts."""
    from clients.models import openable_mappings
    chosen = ib.account_types.select_related("group", "product").order_by("product__sort_order", "group__name")
    return list(chosen) if chosen.exists() else list(openable_mappings("live"))


def type_cap(ib: IBProfile, mapping_id: int) -> Decimal:
    """The most this IB can give a sub-IB on an account type: their own figure for it, or, when they have none, the lowest of their rule's symbol rates."""
    own = type_rate(ib, mapping_id)
    if own is not None:
        return own
    return min((plan_rate(ib.plan, s) for s in _sample_symbols()), default=Decimal("0"))


def set_type_rates(ib: IBProfile, rates: dict[int, Decimal | None], *, actor, parent: IBProfile | None = None, request=None) -> int:
    """Keep USD per lot per account type for `ib` (None = remove). With `parent`, each figure is checked against what the parent earns on that type."""
    allowed = {m.pk for m in my_account_types(parent)} if parent is not None else None
    changed = 0
    with db_tx.atomic():
        for mapping_id, value in rates.items():
            if value is None:                                      # taking a figure back is always allowed
                changed += ib.type_rates.filter(mapping_id=mapping_id).delete()[0]
                continue
            if allowed is not None and mapping_id not in allowed:
                raise AccountRuleError("You can only give down the account types you have.")
            if not value.is_finite() or value < 0 or value > Decimal("100000"):
                raise AccountRuleError("A rate is between 0 and 100000 USD per lot.")
            if parent is not None and value > type_cap(parent, mapping_id):
                raise AccountRuleError(f"You earn {type_cap(parent, mapping_id)} USD per lot on this type, so a sub-IB cannot get {value}. Give them the same or less and keep the rest.")
            row, made = IBTypeRate.objects.update_or_create(ib=ib, mapping_id=mapping_id, defaults={"per_lot": value, "updated_by": actor})
            changed += 1
    if parent is not None:
        given = list(ib.type_rates.values_list("mapping_id", flat=True))
        if given:
            ib.account_types.set(given)                   # the sub-IB's clients can open the types they were given a rate for
    log("ib_type_rates_set", actor=actor, client=ib.client, request=request, detail=f"{ib.code}: {changed} change(s)" + (f" by {parent.code}" if parent else ""))
    return changed


def parse_type_rate(raw) -> Decimal | None:
    """One box: blank = no figure (remove it), otherwise USD per lot."""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return Decimal(text).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise AccountRuleError(f"{text!r} is not an amount.")


def parse_type_rates(post, prefix: str, mapping_ids) -> dict[int, Decimal | None]:
    """Boxes named <prefix><mapping id>."""
    return {mid: parse_type_rate(post.get(f"{prefix}{mid}")) for mid in mapping_ids}


# ---------------------------------------------------------------- corrections

def reverse_commission(c: IBCommission, *, reason: str, actor) -> IBCommission | None:
    """Undo one earning with a linked negative entry. Nothing is ever deleted. Returns None if already reversed."""
    if c.kind == IBCommission.Kind.REVERSAL or c.reversals.exists():
        return None
    row = IBCommission.objects.create(ib=c.ib, source_client=c.source_client, source_account=c.source_account, kind=IBCommission.Kind.REVERSAL,
                                      reference=f"rev:{c.pk}", lots=c.lots, amount=-c.amount, level=c.level, symbol=c.symbol, reversal_of=c,
                                      reason=(reason or "")[:200])
    log("ib_commission_reversed", actor=actor, client=c.source_client, detail=f"{c.ib.code}: {c.amount} ({reason})"[:250])
    return row


def reverse_deal(ticket: int, *, reason: str, actor) -> int:
    """A deal was cancelled or corrected on MT5: reverse every credit it paid, up the whole chain."""
    done = 0
    for c in IBCommission.objects.filter(models.Q(reference=f"deal:{ticket}") | models.Q(reference__startswith=f"deal:{ticket}:D:")):
        done += bool(reverse_commission(c, reason=reason, actor=actor))
    return done


def pay_out(ib: IBProfile, *, actor=None, request=None) -> IBPayout | None:
    """Deposit all pending commissions into the IB's payout account as one MT5 balance operation."""
    pending = list(ib.available_qs())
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


def retry_failed_payout(payout: IBPayout, *, actor) -> int:
    """A payout that failed on MT5 left its earnings marked failed. Make them payable again; nothing is lost or paid twice."""
    if payout.ok:
        raise AccountRuleError("That payout went through.")
    n = IBCommission.objects.filter(payout=payout, status=IBCommission.Status.FAILED).update(status=IBCommission.Status.PENDING, payout=None)
    log("ib_payout_retry", actor=actor, client=payout.ib.client, detail=f"{payout.ib.code}: {n} earning(s) can be paid again")
    return n


def run_commissions(*, days: int = 2, payout: bool = True, actor=None) -> dict:
    """The daily job: scan lots, then pay every IB whose plan has auto payout on."""
    result = scan_lot_commissions(days=days)
    result["payouts"] = []
    if payout:
        ready = models.Q(payout_account__isnull=False) | models.Q(client__reward_to="wallet")
        for ib in IBProfile.objects.filter(ready, status=IBProfile.Status.ACTIVE, plan__auto_payout=True).select_related("plan", "client"):
            if ib.plan.min_payout > 0 and ib.available_total() < ib.plan.min_payout and not ib.payout_requested_at:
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


def allowed_account_types(client) -> list[int] | None:
    """The account types (group mapping ids) a client may open as real accounts, from the IB they joined through: the nearest IB up the
    chain that was given a list decides. None means no limit (no IB, or the IBs above gave no list)."""
    ib = IBProfile.objects.filter(pk=client.referred_by_id).first() if getattr(client, "referred_by_id", None) else None
    while ib is not None:
        ids = list(ib.account_types.values_list("pk", flat=True))
        if ids:
            return ids
        ib = ib.parent
    return None
