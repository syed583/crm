"""Symbol groups and rebate rules.

A symbol group is a list of exact symbols. A rule (an IBPlan) has lines: a symbol group plus either one rebate for all its symbols or a rate
per symbol. Saving a rule writes the lines into exact-symbol rows (IBPlanRate with `line` set), so the commission engine and every money rule
read them exactly as before. Rows from the older system (families, masks, hand-made exact rows) are left alone and still apply.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from django.db import transaction

from clients.services import AccountRuleError

from .models import ContractSize, IBPlan, IBPlanRate, RebateLine, RebateLineRate, SymbolGroup, SymbolGroupMember
from .rules import guarded

MAX_RATE = Decimal("10000")


def money(value) -> Decimal | None:
    """An amount with two decimals, or None when it is not a plain number between 0 and 10000."""
    try:
        number = Decimal(str(value).strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and 0 <= number <= MAX_RATE else None


def clean_group_name(name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name or len(name) > 60:
        raise AccountRuleError("Give the group a name of 1 to 60 characters.")
    return name


def create_group(name: str) -> SymbolGroup:
    name = clean_group_name(name)
    if SymbolGroup.objects.filter(name__iexact=name).exists():
        raise AccountRuleError("A symbol group with this name already exists.")
    return SymbolGroup.objects.create(name=name)


def known_symbols(symbols) -> list[str]:
    """Only symbols the broker's list knows, spelled exactly as the list spells them."""
    wanted = {s.strip() for s in symbols if s and s.strip()}
    return sorted(ContractSize.objects.filter(symbol__in=wanted).values_list("symbol", flat=True))


@transaction.atomic
def add_symbols(group: SymbolGroup, symbols) -> int:
    have = set(group.members.values_list("symbol", flat=True))
    new = [s for s in known_symbols(symbols) if s not in have]
    SymbolGroupMember.objects.bulk_create([SymbolGroupMember(group=group, symbol=s) for s in new])
    if new:
        recompile_group(group)
    return len(new)


@transaction.atomic
def remove_symbols(group: SymbolGroup, symbols) -> int:
    gone = list(group.members.filter(symbol__in=list(symbols)).values_list("symbol", flat=True))
    group.members.filter(symbol__in=gone).delete()
    RebateLineRate.objects.filter(line__group=group, symbol__in=gone).delete()
    if gone:
        recompile_group(group)
    return len(gone)


def compile_plan(plan: IBPlan) -> int:
    """Write the plan's lines as exact-symbol rows. Later lines win for a symbol that sits in two lines. Returns how many rows it wrote."""
    IBPlanRate.objects.filter(plan=plan, line__isnull=False).delete()
    chosen: dict[str, tuple[RebateLine, str, Decimal]] = {}
    for line in plan.lines.select_related("group").prefetch_related("group__members", "symbol_rates"):
        custom = {r.symbol.upper(): r.per_lot for r in line.symbol_rates.all()}           # a rate set on the rule itself wins over the group's
        for member in line.group.members.all():
            if line.mode == RebateLine.Mode.CUSTOM and member.rate is not None and member.symbol.upper() not in custom:
                custom[member.symbol.upper()] = member.rate
            if line.mode == RebateLine.Mode.SAME:
                chosen[member.symbol.upper()] = (line, member.symbol, line.per_lot)
            elif member.symbol.upper() in custom:           # custom: a symbol with no rate of its own uses the rule's base rate
                chosen[member.symbol.upper()] = (line, member.symbol, custom[member.symbol.upper()])
    # a hand-made exact row from the older system would clash with a rule row for the same symbol: the rule wins
    IBPlanRate.objects.filter(plan=plan, line__isnull=True, symbol_mask__in=[v[1] for v in chosen.values()]).delete()
    IBPlanRate.objects.bulk_create([IBPlanRate(plan=plan, symbol_mask=symbol, per_lot=rate, line=line, markup_per_lot=line.markup_per_lot or None)
                                    for line, symbol, rate in chosen.values()])      # the group's markup travels with each symbol row, so the checks run per group
    return len(chosen)


def recompile_group(group: SymbolGroup) -> None:
    for plan in IBPlan.objects.filter(lines__group=group).distinct():
        save_rule(plan)


def save_rule(plan: IBPlan) -> None:
    """Compile a rule inside the money rules: a sub-IB above its parent, or rebates above the company's markup, are refused (nothing is saved)."""
    with guarded():
        compile_plan(plan)


def add_line(plan: IBPlan, group: SymbolGroup, *, mode: str, per_lot: Decimal, markup: Decimal | None = None) -> RebateLine:
    if mode not in RebateLine.Mode.values:
        raise AccountRuleError("Choose Same rebate for all, or Custom rate per symbol.")
    if plan.lines.filter(group=group).exists():
        raise AccountRuleError("This rule already has a line for that symbol group.")
    if not group.members.exists():
        raise AccountRuleError("That symbol group has no symbols yet. Add symbols to it first.")
    with transaction.atomic():
        line = RebateLine.objects.create(plan=plan, group=group, mode=mode, per_lot=per_lot, position=plan.lines.count(), markup_per_lot=markup)
        save_rule(plan)
    return line


def change_line(line: RebateLine, *, mode: str | None = None, per_lot: Decimal | None = None, markup=...) -> None:
    """Change a line. Anything left out stays as it is; markup=None clears the group's markup."""
    mode = mode or line.mode
    if mode not in RebateLine.Mode.values:
        raise AccountRuleError("Choose Same rebate for all, or Custom rate per symbol.")
    with transaction.atomic():
        line.mode = mode
        if per_lot is not None:
            line.per_lot = per_lot
        if markup is not ...:
            line.markup_per_lot = markup
        line.save(update_fields=["mode", "per_lot", "markup_per_lot"])
        save_rule(line.plan)


def overlapping_symbols(plan: IBPlan) -> dict[str, list[str]]:
    """Symbols that sit in two or more groups of one rule: {symbol: [group names]}. The later group wins, so the owner should know."""
    seen: dict[str, list[str]] = {}
    for line in plan.lines.select_related("group").prefetch_related("group__members"):
        for member in line.group.members.all():
            seen.setdefault(member.symbol, []).append(line.group.name)
    return {s: names for s, names in seen.items() if len(names) > 1}


def delete_rule(plan: IBPlan) -> None:
    """Delete a rule. Refused while any IB is on it (the IB would be left with no rebate)."""
    if plan.ibprofile_set.exists():
        raise AccountRuleError("IBs are still on this rule. Give them another rule first, then delete this one.")
    plan.delete()


def delete_line(line: RebateLine) -> None:
    plan = line.plan
    with transaction.atomic():
        line.delete()                                    # its compiled rows go with it
        save_rule(plan)


@transaction.atomic
def save_group_page(group: SymbolGroup, *, ticked: set[str], was: set[str], rates: dict[str, Decimal | None], shown: set[str]) -> dict:
    """One save for a page of the group screen: tick = in the group, plus the rate box of each symbol. Only symbols shown on the page are touched.
    A rate typed for a symbol that is not ticked puts it in the group. Rules that use the group are rebuilt once, inside the money rules."""
    have = {m.symbol: m for m in group.members.all()}
    known = set(known_symbols(shown))
    unticked = {s for s in was if s not in ticked and s in shown}                       # the person took the tick off
    add = {s for s in (ticked | {s for s, r in rates.items() if r is not None and s not in unticked}) if s in known and s not in have}
    drop = {s for s in unticked if s in have}
    SymbolGroupMember.objects.bulk_create([SymbolGroupMember(group=group, symbol=s, rate=rates.get(s)) for s in sorted(add)])
    group.members.filter(symbol__in=drop).delete()
    RebateLineRate.objects.filter(line__group=group, symbol__in=drop).delete()
    changed = 0
    for symbol, rate in rates.items():
        member = have.get(symbol)
        if member is None or symbol in drop or member.rate == rate:
            continue
        member.rate = rate
        member.save(update_fields=["rate"])
        changed += 1
    if add or drop or changed:
        recompile_group(group)
    return {"added": len(add), "removed": len(drop), "rates": changed}
