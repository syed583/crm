"""Read-only report on the rebate model: custom copies, older fallbacks, symbols with more than one source. Changes nothing. IB codes only."""

from django.core.management.base import BaseCommand
from django.db.models import Count

from ib.models import IBPlan, IBPlanRate, IBProfile, RebateLine, RebateLineRate, SymbolGroup
from ib.rebate_rules import overlapping_symbols


class Command(BaseCommand):
    help = "Report: IBs on a private copy of a plan, rules with an older fallback rate, symbols with two sources of a rebate. Read-only."

    def handle(self, *args, **opts):
        out = self.stdout.write
        out("== 1. IBs on a custom copy of a plan (made by the removed 'Custom rebate for this IB' card) ==")
        copies = [ib for ib in IBProfile.objects.select_related("plan").exclude(plan__isnull=True) if ib.plan.owner_ib_id == ib.pk]
        for ib in copies:
            rows = ib.plan.rates.count()
            out(f"  {ib.code}: plan '{ib.plan.name}', base {ib.plan.per_lot}, {rows} rate row(s). To merge: give this IB a normal rule on the rule page.")
        out("  none" if not copies else f"  {len(copies)} found")
        subs = IBPlan.objects.filter(owner_ib__isnull=False).exclude(pk__in=[ib.plan_id for ib in copies]).count()
        out(f"  (sub-IB plans given by a parent, which are normal and stay: {subs})")

        out("\n== 2. Rules with an older fallback rate (the old 'all other symbols') ==")
        n = 0
        for plan in IBPlan.objects.filter(owner_ib__isnull=True, per_lot__gt=0).order_by("name"):
            codes = list(IBProfile.objects.filter(plan=plan).values_list("code", flat=True))
            out(f"  {plan.name}: fallback {plan.per_lot}; IBs: {', '.join(codes) or 'none'}")
            n += 1
        out("  none" if not n else f"  {n} found")

        out("\n== 3. Symbols that have more than one source in a rule ==")
        found = 0
        for plan in IBPlan.objects.filter(owner_ib__isnull=True).order_by("name"):
            two = overlapping_symbols(plan)
            if two:
                found += 1
                out(f"  {plan.name}: {len(two)} symbol(s) in two groups, for example " + ", ".join(f"{s} ({' + '.join(names)})" for s, names in list(two.items())[:5]))
            covered = set(plan.rates.filter(line__isnull=False).values_list("symbol_mask", flat=True))
            old = [r for r in plan.rates.filter(line__isnull=True) if any(r.matches(s) for s in list(covered)[:3000])]
            if old:
                found += 1
                out(f"  {plan.name}: {len(old)} older row(s) also match grouped symbols (the exact symbol row wins, then masks, then families): " +
                    ", ".join(f"{r.label}={r.per_lot}" for r in old[:6]))
        out("  none" if not found else f"  {found} rule(s) with a second source")

        out("\n== 4. Per-rule rate overrides (an old hidden source: RebateLineRate) ==")
        over = RebateLineRate.objects.values("line__plan__name").annotate(n=Count("pk"))
        for row in over:
            out(f"  {row['line__plan__name']}: {row['n']} override(s)")
        out("  none" if not over else "")

        out("\n== 5. Groups ==")
        for g in SymbolGroup.objects.annotate(n=Count("members", distinct=True)).order_by("name"):
            rated = g.members.exclude(rate__isnull=True).count()
            used = list(IBPlan.objects.filter(lines__group=g).values_list("name", flat=True))
            out(f"  {g.name}: {g.n} symbol(s), {rated} with a rebate, used by: {', '.join(used) or 'no rule'}")
        out("\nRead-only: nothing was changed.")
