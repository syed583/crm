"""Staff pages for symbol groups and rebate rules (Owner only): make a group of symbols, make a rule from groups, give the rule to an IB."""

from urllib.parse import urlencode

from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import models
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from clients.models import log
from clients.services import AccountRuleError
from core.decorators import role_required
from core.parsing import safe_int

from . import rebate_rules as rr
from .models import ContractSize, IBPlan, IBPlanRate, IBProfile, RebateLine, SymbolGroup, SymbolGroupMember
from .rules import guarded

PAGE = 100


def _load_symbol_list(request) -> None:
    """Fill the symbol table from the broker's list that ships with the CRM. It writes only the symbol table, never a rule or a rate."""
    from io import StringIO
    from django.core.management import call_command
    out = StringIO()
    call_command("load_contract_sizes", stdout=out)
    messages.success(request, "The symbol list is loaded. " + out.getvalue().strip().splitlines()[0])


def _page_number(request) -> int:
    return safe_int(request.GET.get("page") or request.POST.get("page"), 1, 1)


def popup_context():
    """The symbol groups for the Add Rebate Rule popup of the IB list."""
    return {"rp_groups": list(SymbolGroup.objects.annotate(n=models.Count("members", distinct=True)).order_by("name"))}


@role_required("Owner")
def symbol_list_json(request):
    """Every symbol the company has a contract size for, for the Add Symbol Group popup (loaded when it is opened)."""
    return JsonResponse({"symbols": list(ContractSize.objects.order_by("symbol").values_list("symbol", flat=True))})


@role_required("Owner")
def symbol_groups(request):
    if request.method == "POST":
        if request.POST.get("action") == "load_symbols":
            _load_symbol_list(request)
            return redirect("ib_symbol_groups")
        if request.POST.get("action") == "delete":
            doomed = SymbolGroup.objects.filter(pk=safe_int(request.POST.get("group"), 0)).first()
            if doomed is None:
                messages.error(request, "That group is already gone.")
            elif doomed.lines.exists():
                messages.error(request, f"{doomed.name} is used by a rebate rule. Take it out of the rules first.")
            else:
                name = doomed.name
                doomed.delete()
                log("settings_changed", actor=request.user, request=request, detail=f"IB symbol group {name} deleted")
                messages.success(request, f"Group {name} deleted.")
            return redirect("ib_symbol_groups")
        try:
            group = rr.create_group(request.POST.get("name", ""))
            chosen = rr.add_symbols(group, request.POST.getlist("symbols")) if request.POST.getlist("symbols") else 0
        except AccountRuleError as exc:
            messages.error(request, str(exc))
            return redirect("ib_symbol_groups")
        log("settings_changed", actor=request.user, request=request, detail=f"IB symbol group {group.name} created with {chosen} symbol(s)")
        messages.success(request, f"Group {group.name} is made with {chosen} symbol(s). Type the rebate of each symbol below.")
        return redirect("ib_symbol_group", pk=group.pk)
    q = (request.GET.get("q") or "").strip()[:60]
    groups = SymbolGroup.objects.annotate(n=models.Count("members", distinct=True), rules=models.Count("lines", distinct=True))
    if q:
        groups = groups.filter(models.Q(name__icontains=q) | models.Q(members__symbol__icontains=q)).distinct()
    groups = list(groups.order_by("name"))
    members: dict[int, list] = {}
    for gid, symbol, rate in SymbolGroupMember.objects.filter(group_id__in=[g.pk for g in groups]).order_by("symbol").values_list("group_id", "symbol", "rate"):
        members.setdefault(gid, []).append((symbol, rate))
    for g in groups:
        rows = members.get(g.pk, [])
        g.preview, g.more, g.rated = [s for s, _ in rows[:14]], max(0, len(rows) - 14), sum(1 for _, r in rows if r is not None)
    symbols = list(ContractSize.objects.order_by("symbol").values_list("symbol", flat=True))
    return render(request, "ib/symbol_groups.html", {"groups": groups, "q": q, "symbols": symbols, "total": len(groups)})


@role_required("Owner")
def symbol_group(request, pk):
    group = get_object_or_404(SymbolGroup, pk=pk)
    q = (request.GET.get("q") or request.POST.get("q") or "").strip()
    back = reverse("ib_symbol_group", args=[group.pk]) + "?" + urlencode({"q": q, "show": request.POST.get("show") or request.GET.get("show") or "all", "page": _page_number(request)})
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "load_symbols":
                _load_symbol_list(request)
            elif action == "rename":
                name = rr.clean_group_name(request.POST.get("name", ""))
                if SymbolGroup.objects.filter(name__iexact=name).exclude(pk=group.pk).exists():
                    raise AccountRuleError("A symbol group with this name already exists.")
                group.name = name
                group.save(update_fields=["name"])
                messages.success(request, "Renamed.")
            elif action == "delete":
                if group.lines.exists():
                    raise AccountRuleError("A rule still uses this group. Take it out of the rules first.")
                group.delete()
                messages.success(request, "Group deleted.")
                return redirect("ib_symbol_groups")
            elif action == "save_page":
                state = {k[2:]: v for k, v in request.POST.items() if k.startswith("s|")}      # "1|10.00": was ticked, old rate
                shown = set(state)
                ticked = {k[3:] for k in request.POST if k.startswith("in|")}
                was = {sym for sym, v in state.items() if v.startswith("1")}
                rates, bad = {}, 0
                for key, value in request.POST.items():
                    if not key.startswith("rate|"):
                        continue
                    symbol, new = key[5:], value.strip()
                    if new == state.get(symbol, "0|").partition("|")[2].strip():
                        continue
                    if new == "":
                        rates[symbol] = None
                    elif rr.money(new) is None:
                        bad += 1
                    else:
                        rates[symbol] = rr.money(new)
                fill = rr.money(request.POST.get("fill")) if (request.POST.get("fill") or "").strip() else None
                if (request.POST.get("fill") or "").strip() and fill is None:
                    raise AccountRuleError("The rebate for all ticked symbols must be an amount, for example 8.00.")
                if fill is not None:                                                  # one rebate for every ticked symbol on the page
                    for symbol in ticked:
                        rates[symbol] = fill
                done = rr.save_group_page(group, ticked=ticked, was=was, rates=rates, shown=shown)
                text = f"Saved: {done['added']} added, {done['removed']} taken out, {done['rates']} rate(s) changed."
                (messages.error(request, f"{bad} value(s) were not amounts and were left as they were. " + text) if bad else messages.success(request, text))
            elif action == "add_all":
                if not q:
                    raise AccountRuleError("Type something in the search box first. Then every symbol found can be added at once.")
                found = ContractSize.objects.filter(models.Q(symbol__icontains=q) | models.Q(description__icontains=q)).values_list("symbol", flat=True)[:3000]
                n = rr.add_symbols(group, found)
                messages.success(request, f"{n} symbol(s) added.")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return redirect(back)
    mine = {m.symbol: m.rate for m in group.members.all()}
    show = request.GET.get("show", "all")
    symbols = ContractSize.objects.all()
    if show == "in":
        symbols = symbols.filter(symbol__in=list(mine))
    if q:
        symbols = symbols.filter(models.Q(symbol__icontains=q) | models.Q(description__icontains=q))
    rows = [{"symbol": r.symbol, "description": r.description, "contract": r.contract_size, "in": r.symbol in mine, "rate": mine.get(r.symbol)}
            for r in symbols.order_by("symbol")[:3000]]                          # every symbol on one page
    return render(request, "ib/symbol_group.html", {"group": group, "count": len(mine), "q": q, "show": show, "rows": rows,
                                                    "loaded": ContractSize.objects.exists(), "rules": IBPlan.objects.filter(lines__group=group).distinct()})


def _rules():
    return IBPlan.objects.filter(owner_ib__isnull=True).annotate(
        n_lines=models.Count("lines", distinct=True), n_ibs=models.Count("ibprofile", distinct=True)).order_by("name")


@role_required("Owner")
def rules_list(request):
    if request.method == "POST":
        name = " ".join((request.POST.get("name") or "").split())[:60]
        if not name or IBPlan.objects.filter(name__iexact=name).exists():
            messages.error(request, "Give the rule a new name.")
        else:
            plan = IBPlan.objects.create(name=name, per_lot=Decimal("0"))
            added, skipped = 0, []
            for group in SymbolGroup.objects.filter(pk__in=[safe_int(v, 0) for v in request.POST.getlist("groups")]).order_by("name"):
                try:
                    rr.add_line(plan, group, mode="custom", per_lot=Decimal("0"))
                    added += 1
                except AccountRuleError:                                    # a group with no symbol cannot be in a rule yet
                    skipped.append(group.name)
            log("settings_changed", actor=request.user, request=request, detail=f"IB rebate rule {name} created with {added} group(s)")
            messages.success(request, f"Rule {name} is made with {added} symbol group(s). Set each group's company markup here if you want it checked, then give the rule to IBs.")
            if skipped:
                messages.warning(request, "Not added, because they have no symbols yet: " + ", ".join(skipped) + ".")
            return redirect("ib_rule", pk=plan.pk)
        return redirect("ib_plans")
    q = (request.GET.get("q") or "").strip()[:60]
    state = request.GET.get("status", "")
    rules_qs = _rules()
    if q:
        rules_qs = rules_qs.filter(models.Q(name__icontains=q) | models.Q(lines__group__name__icontains=q)).distinct()
    if state in ("on", "off"):
        rules_qs = rules_qs.filter(active=(state == "on"))
    rules = list(rules_qs)
    lines_of: dict[int, list] = {}
    for line in RebateLine.objects.filter(plan_id__in=[r.pk for r in rules]).select_related("group").annotate(n=models.Count("group__members")).order_by("position", "pk"):
        lines_of.setdefault(line.plan_id, []).append(line)
    spread = {row["plan_id"]: row for row in IBPlanRate.objects.filter(plan_id__in=[r.pk for r in rules], line__isnull=False).values("plan_id").annotate(lo=models.Min("per_lot"), hi=models.Max("per_lot"))}
    for r in rules:
        r.lines_list, r.spread = lines_of.get(r.pk, []), spread.get(r.pk)
    by_rule: dict[int, list] = {}
    custom = []
    for ib in IBProfile.objects.exclude(plan__isnull=True).select_related("plan", "client__user").order_by("code"):
        if ib.plan.owner_ib_id == ib.pk:
            custom.append(ib)                                  # on a private copy made by the removed custom rebate card
        else:
            by_rule.setdefault(ib.plan_id, []).append(ib)
    for r in rules:
        r.ib_list = by_rule.get(r.pk, [])
    return render(request, "ib/rules.html", {"rules": rules, "groups": SymbolGroup.objects.count(), "custom": custom, "q": q, "state": state,
                                             "all_groups": SymbolGroup.objects.annotate(n=models.Count("members")).order_by("name")})


RULE_FIELDS = (("deposit_percent", "Share of deposits, %"), ("cpa_amount", "Per funded client (CPA), USD"), ("cpa_min_deposit", "CPA minimum deposit"),
               ("min_payout", "Minimum payout"))


@role_required("Owner")
def rule_detail(request, pk):
    plan = get_object_or_404(IBPlan, pk=pk, owner_ib__isnull=True)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "save":
                name = " ".join((request.POST.get("name") or "").split())[:60]
                if not name or IBPlan.objects.filter(name__iexact=name).exclude(pk=plan.pk).exists():
                    raise AccountRuleError("Give the rule a name no other rule has.")
                plan.name = name
                fields = ["name"]
                for key, _ in RULE_FIELDS:
                    if key in request.POST:
                        value = rr.money(request.POST.get(key) or "0")
                        if value is None:
                            raise AccountRuleError("Payout settings must be amounts.")
                        setattr(plan, key, value)
                        fields.append(key)
                plan.description = (request.POST.get("description") or "")[:300]
                plan.auto_payout = request.POST.get("auto_payout") == "on"
                plan.active = request.POST.get("active") == "on"
                fields += ["description", "auto_payout", "active"]
                with guarded():
                    plan.save(update_fields=fields)
                messages.success(request, "Rule saved.")
            elif action == "add_line":
                group = get_object_or_404(SymbolGroup, pk=safe_int(request.POST.get("group"), 0))
                rr.add_line(plan, group, mode="custom", per_lot=Decimal("0"))          # the rates are the ones typed in the group
                messages.success(request, f"{group.name} is in the rule. Its rebates are the ones set in the group.")
            elif action == "set_markup":
                line = get_object_or_404(RebateLine, pk=safe_int(request.POST.get("line"), 0), plan=plan)
                text = (request.POST.get("markup_per_lot") or "").strip()
                markup = rr.money(text) if text else None
                if text and markup is None:
                    raise AccountRuleError("The company's markup must be an amount, or empty when it is not set.")
                rr.change_line(line, markup=markup)
                messages.success(request, f"Markup of {line.group.name} saved." if markup else f"Markup of {line.group.name} cleared (not checked).")
            elif action == "delete_rule":
                rr.delete_rule(plan)
                log("settings_changed", actor=request.user, request=request, detail=f"IB rebate rule {plan.name} deleted")
                messages.success(request, "Rule deleted.")
                return redirect("ib_plans")
            elif action == "delete_line":
                rr.delete_line(get_object_or_404(RebateLine, pk=safe_int(request.POST.get("line"), 0), plan=plan))
                messages.success(request, "Line removed.")
            elif action == "give":
                picked = IBProfile.objects.filter(pk__in=[safe_int(v, 0) for v in request.POST.getlist("ib")], parent__isnull=True,
                                                  status=IBProfile.Status.ACTIVE).select_related("plan")
                moved = [ib.code for ib in picked if ib.plan_id != plan.pk]
                with guarded():
                    for ib in picked:
                        if ib.plan_id != plan.pk:
                            ib.plan = plan
                            ib.save(update_fields=["plan"])
                messages.success(request, f"Rule {plan.name} is now given to {', '.join(moved)}." if moved else "Those IBs already have this rule.")
            elif action == "drop_old":
                with guarded():
                    n, _ = IBPlanRate.objects.filter(plan=plan, line__isnull=True, pk__in=[safe_int(v, 0) for v in request.POST.getlist("old")]).delete()
                messages.success(request, f"{n} older rate(s) removed.")
            log("settings_changed", actor=request.user, request=request, detail=f"IB rebate rule {plan.name}: {action}")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return redirect("ib_rule", pk=plan.pk)
    used = {line.group_id for line in plan.lines.all()}
    return render(request, "ib/rule.html", {
        "plan": plan, "lines": plan.lines.select_related("group").annotate(n=models.Count("group__members", distinct=True), rated=models.Count("group__members", filter=models.Q(group__members__rate__isnull=False), distinct=True)), "payout_fields": [(k, l, getattr(plan, k)) for k, l in RULE_FIELDS],
        "groups": [g for g in SymbolGroup.objects.annotate(n=models.Count("members")) if g.pk not in used and g.n],
        "old_rates": plan.rates.filter(line__isnull=True), "ibs": IBProfile.objects.filter(plan=plan).select_related("client__user"),
        "top_ibs": IBProfile.objects.filter(parent__isnull=True, status=IBProfile.Status.ACTIVE).select_related("client__user", "plan").order_by("code"),
        "overlaps": rr.overlapping_symbols(plan)})
