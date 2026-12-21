"""Two rules that protect the company's money on every lot, and the per-lot picture for staff.

1. A sub-IB's rebate may never be above the rebate of the IB above it (for any family of symbols).
2. The rebate the top IB gets on a lot, plus the spread earning of the chain, may never be above the company's markup per lot.
   A markup of 0 means "not set": nothing is checked until staff fill it in.

Both rules are enforced when something is saved. `guarded()` wraps a save: it counts the broken rules before and after, and when the save
creates a new one, or makes an old one worse, it undoes the save and says why. Problems that were already there are left alone (and are
listed by `violations()` / the `ib_rules_report` command), so old data never blocks an unrelated change.
"""

from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal

from django.db import connection, models, transaction as db_tx

from clients.services import AccountRuleError

from .models import ContractSize, IBPlan, IBPlanRate, IBProfile, plan_rate

# one typical symbol per family: the markup and the rates are compared on these
FAMILY_SAMPLES = {"forex": "EURUSD", "gold": "XAUUSD", "silver": "XAGUSD", "indices": "US30", "energy": "USOIL", "crypto": "BTCUSD", "other": "AAPL"}

_columns_ok = False


def has_markup_columns() -> bool:
    """False until the migration that adds the markup columns has been applied (the rate rule works without them)."""
    global _columns_ok
    if _columns_ok:
        return True
    with connection.cursor() as cursor:
        names = {c.name for c in connection.introspection.get_table_description(cursor, IBPlan._meta.db_table)}
    _columns_ok = "markup_per_lot" in names
    return _columns_ok


def _family(symbol: str) -> str:
    from mt5.instruments import category
    return category(symbol or "")


def plan_markup(plan, symbol: str) -> Decimal:
    """The company's markup in USD per lot for a symbol on this plan (0 = not set). Same order as plan_rate: exact, mask, family, base."""
    if plan is None:
        return Decimal("0")
    for r in sorted(plan.rates.all(), key=lambda r: (r.symbol_mask.startswith("@"), "*" in r.symbol_mask)):
        if r.matches(symbol):
            return r.markup_per_lot if r.markup_per_lot is not None else plan.markup_per_lot
    return plan.markup_per_lot


def rate_over_cap(child_plan, parent_plan, symbols=None) -> list[tuple[str, Decimal, Decimal]]:
    """(symbol, child rate, parent rate) for every symbol where the child's plan pays more than the parent's."""
    if child_plan is None or parent_plan is None:
        return []
    if symbols is None:
        from .services import _sample_symbols
        symbols = _sample_symbols()
    symbols = list(dict.fromkeys(list(symbols) + [r.symbol_mask.upper() for r in child_plan.rates.all()
                                                  if not r.symbol_mask.startswith("@") and "*" not in r.symbol_mask]))   # a symbol set by hand is checked too
    out = []
    for symbol in symbols:
        mine, cap = plan_rate(child_plan, symbol), plan_rate(parent_plan, symbol)
        if mine > cap:
            out.append((symbol, mine, cap))
    return out


def check_move(ib: IBProfile, new_parent: IBProfile | None) -> None:
    """Refuse to put an IB under a parent whose rates are lower than the IB's own."""
    if new_parent is None or ib.plan_id is None or new_parent.plan_id is None:
        return
    bad = rate_over_cap(ib.plan, new_parent.plan)
    if bad:
        symbol, mine, cap = bad[0]
        raise AccountRuleError(f"{ib.code} pays {mine} USD per lot on {symbol}, but {new_parent.code} gets only {cap}. "
                               "A sub-IB's rate cannot be above the rate of the IB above. Lower the rate first, or choose another parent.")


def _ibs(markup_columns: bool):
    from django.db.models import Prefetch
    qs = IBProfile.objects.exclude(status=IBProfile.Status.REJECTED).select_related("plan", "parent__plan", "spread_option")
    rates = IBPlanRate.objects.all()
    if not markup_columns:                      # before the migration: never read the new columns
        qs = qs.defer("plan__markup_per_lot", "parent__plan__markup_per_lot")
        rates = rates.defer("markup_per_lot")
    return qs.prefetch_related(Prefetch("plan__rates", queryset=rates), Prefetch("parent__plan__rates", queryset=rates))


def _spread_usd(ib: IBProfile) -> Decimal:
    o = ib.spread_option
    return o.usd_per_lot if o is not None and o.active else Decimal("0")


def _symbols_of(plan, sample) -> list[str]:
    """Where a plan can differ by symbol: the family samples, its exact symbols and one symbol for each mask."""
    out = list(FAMILY_SAMPLES.values())
    for r in plan.rates.all():
        if r.symbol_mask.startswith("@"):
            continue
        if "*" not in r.symbol_mask:
            out.append(r.symbol_mask.upper())
        else:
            hit = next((s for s in sample if r.matches(s)), None)
            if hit:
                out.append(hit)
    return list(dict.fromkeys(out))


def violations() -> dict[str, tuple[Decimal, str]]:
    """Every rule that is broken right now: key -> (how far over, plain text). Read-only."""
    from .services import _sample_symbols
    columns = has_markup_columns()
    ibs = list(_ibs(columns))
    sample = _sample_symbols()
    out: dict[str, tuple[Decimal, str]] = {}

    def note(key, excess, text):
        if key not in out or excess > out[key][0]:
            out[key] = (excess, text)

    # rule 1: a sub-IB's rate is never above its parent's
    for ib in ibs:
        if ib.parent_id and ib.plan_id and ib.parent is not None and ib.parent.plan_id:
            for symbol, mine, cap in rate_over_cap(ib.plan, ib.parent.plan, sample):
                note(f"cap:{ib.pk}:{_family(symbol)}", mine - cap,
                     f"{ib.code} pays {mine} USD per lot on {symbol}, above {ib.parent.code} ({cap}).")
    if not columns:
        return out

    # rule 2: the top IB's rebate (plus the spread earning of the chain) is never above the company's markup per lot
    kids: dict[int, list[IBProfile]] = {}
    for ib in ibs:
        if ib.parent_id:
            kids.setdefault(ib.parent_id, []).append(ib)

    def worst_spread(ib, seen=()):
        if ib.pk in seen:
            return Decimal("0")
        return max([_spread_usd(ib)] + [worst_spread(c, seen + (ib.pk,)) for c in kids.get(ib.pk, [])])

    for plan in IBPlan.objects.filter(owner_ib__isnull=True).prefetch_related("rates"):
        for symbol in _symbols_of(plan, sample):
            markup, rate = plan_markup(plan, symbol), plan_rate(plan, symbol)
            if markup > 0 and rate > markup:
                note(f"plan:{plan.pk}:{_family(symbol)}", rate - markup,
                     f"Plan {plan.name} pays {rate} USD per lot on {symbol}, but the company's markup there is {markup}.")
    for ib in ibs:
        if ib.parent_id or ib.plan_id is None:
            continue
        spread = worst_spread(ib)
        if spread <= 0 and ib.plan.owner_ib_id is None:      # an owner plan with no spread earning is already covered by the plan check above
            continue
        for symbol in _symbols_of(ib.plan, sample):
            markup, rate = plan_markup(ib.plan, symbol), plan_rate(ib.plan, symbol)
            if markup > 0 and rate + spread > markup:
                note(f"chain:{ib.pk}:{_family(symbol)}", rate + spread - markup,
                     f"{ib.code}: rebate {rate} + spread earning {spread} = {rate + spread} USD per lot on {symbol}, above the company's markup {markup}.")
    return out


@contextmanager
def guarded(hide: bool = False):
    """Wrap a save. If it creates a broken rule, or makes a broken one worse, nothing is saved and AccountRuleError says why.
    hide=True is for saves a partner can trigger: the company's markup is staff-only, so the partner gets a plain message without figures."""
    before = violations()
    with db_tx.atomic():
        yield
        after = violations()
        bad = [text for key, (excess, text) in after.items() if key not in before or excess > before[key][0]]
        if bad and hide:
            raise AccountRuleError("This choice is not available for your account. Please ask our team.")
        if bad:
            shown = "; ".join(dict.fromkeys(bad[:4]))
            raise AccountRuleError(f"Not saved. {shown}" + (f" (and {len(bad) - 4} more)" if len(bad) > 4 else ""))


class ContractSizeError(AccountRuleError):
    """The markup of a symbol cannot be worked out: the symbol, its contract size, its digits or a USD profit currency is missing."""


def markup_usd_per_lot(symbol: str, points, *, standard: bool = False) -> Decimal:
    """A spread markup in points as USD per lot of that exact MT5 symbol: points x one point (10 ** -digits) x contract size.
    standard=True gives it per standard lot instead (the lot the rebates are counted in: a .cnt contract counts as a fraction).
    The symbol is looked up by its exact name, never by its base name. Nothing is guessed: a missing symbol, contract size or digits,
    or a profit currency other than USD (no conversion rate is held), raises ContractSizeError."""
    row = ContractSize.objects.filter(symbol=symbol).first()
    if row is None:
        raise ContractSizeError(f"{symbol} is not in the contract size list. The exact symbol name of the account's group is needed.")
    if row.contract_size is None:
        raise ContractSizeError(f"{symbol} has no contract size in the list. Provide a value before a markup is worked out for it.")
    if row.digits is None:
        raise ContractSizeError(f"{symbol} has no digits in the list.")
    if row.profit_currency.upper() != "USD":
        raise ContractSizeError(f"{symbol} pays its profit in {row.profit_currency or 'an unknown currency'}: a rate to USD is needed first.")
    contract = row.contract_size
    if standard:
        from mt5.instruments import standard_sizes
        sizes = standard_sizes({r.symbol: float(r.contract_size) for r in ContractSize.objects.exclude(contract_size__isnull=True)})
        from mt5.instruments import instrument
        contract = Decimal(str(sizes.get(instrument(symbol), float(row.contract_size))))
    return (Decimal(str(points)) * (Decimal(10) ** -row.digits) * contract).quantize(Decimal("0.01"))


def per_lot_split(ib: IBProfile, symbol: str, lots: Decimal = Decimal("1")) -> dict:
    """For staff: what one client lot (of a client of this IB) pays. The shares add up to the top IB's rebate; the company keeps
    the markup less the top IB's rebate less the spread earning. `keeps` is None when no markup is set for the top IB's plan."""
    from .services import differential_credits
    chain = ib.chain_up()
    top = chain[-1]
    shares = [(owner, amount, level) for owner, amount, level in differential_credits(chain, symbol, lots)]
    top_rebate = (plan_rate(top.plan, symbol) * lots).quantize(Decimal("0.01"))
    spread = (_spread_usd(ib) * lots).quantize(Decimal("0.01"))
    markup = (plan_markup(top.plan, symbol) * lots).quantize(Decimal("0.01")) if has_markup_columns() else Decimal("0")
    keeps = (markup - top_rebate - spread) if markup > 0 else None
    return {"symbol": symbol, "lots": lots, "top": top, "top_rebate": top_rebate, "shares": shares, "spread": spread, "markup": markup, "keeps": keeps,
            "over": keeps is not None and keeps < 0}
