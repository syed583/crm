"""Symbol mapping: which symbol names, on our server and at each LP, are the same instrument."""

from __future__ import annotations

from core.parsing import safe_int
from collections import defaultdict

from django.contrib import messages
from django.shortcuts import redirect, render

from clients.models import log
from core.decorators import money_role_required
from mt5 import instruments
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import LPSnapshot, SymbolAlias


def load_overrides() -> None:
    instruments.OVERRIDES = dict(SymbolAlias.objects.values_list("symbol", "instrument"))


def build(contracts: dict[str, float], *, only_lp: bool, query: str = "", family: str = "") -> list[dict]:
    """One row per instrument with its names here and at each LP.

    only_lp keeps the instruments some LP offers that we also have, plus anything an LP actually traded that we do not.
    """
    snapshots = list(LPSnapshot.objects.all())
    names = [s.lp_name for s in snapshots]
    ours, theirs, traded = defaultdict(list), defaultdict(lambda: defaultdict(list)), set()
    for symbol, size in contracts.items():
        ours[instruments.instrument(symbol)].append((symbol, size))
    for snap in snapshots:
        for symbol, size in {**snap.offered, **snap.symbols}.items():
            theirs[instruments.match_to(symbol, ours)][snap.lp_name].append((symbol, size))
        traded |= {instruments.match_to(symbol, ours) for symbol in snap.symbols}
    keys = {k for k in theirs if k in ours or k in traded} if only_lp else set(ours) | set(theirs)
    if query:
        q = query.upper()
        keys = {k for k in set(ours) | set(theirs) if q in k or any(q in s.upper() for s, _ in ours.get(k, []))
                or any(q in s.upper() for rows in theirs.get(k, {}).values() for s, _ in rows)}
    if family:
        keys = {k for k in keys if instruments.category(k) == family}
    kinds = dict(instruments.CATEGORIES)
    return [{"instrument": k, "family": kinds[instruments.category(k)], "ours": sorted(ours.get(k, [])),
             "lps": [(name, sorted(theirs[k].get(name, [])) if k in theirs else []) for name in names],
             "missing": k not in ours, "traded": k in traded} for k in sorted(keys, key=lambda k: (k in ours, k not in traded, k))]


def totals(rows: list[dict]) -> list[tuple[str, int]]:
    """How many of the shown instruments of ours each LP offers."""
    count = defaultdict(int)
    for r in rows:
        for name, found in r["lps"]:
            count[name] += bool(found and not r["missing"])
    return list(count.items())


@money_role_required
def symbol_mapping(request):
    if request.method == "POST":
        if request.POST.get("action") == "remove":
            SymbolAlias.objects.filter(pk=safe_int(request.POST.get("id"), 0)).delete()
        else:
            symbol, target = request.POST.get("symbol", "").strip()[:40], request.POST.get("instrument", "").strip().upper()[:40]
            if symbol and target:
                SymbolAlias.objects.update_or_create(symbol=symbol, defaults={"instrument": target})
                messages.success(request, f"{symbol} is now treated as {target}.")
            else:
                messages.error(request, "Write both the symbol name and the instrument it is.")
        log("symbol_mapping_changed", actor=request.user, request=request, detail=request.POST.get("symbol", "")[:60])
        return redirect("symbol_mapping")
    load_overrides()
    show_all, query, family = request.GET.get("all") == "1", request.GET.get("q", "").strip(), request.GET.get("type", "")
    contracts, error = {}, ""
    try:
        with get_manager_service() as svc:
            contracts = svc.contract_sizes()
    except ManagerServiceError as exc:
        error = str(exc)
    rows = build(contracts, only_lp=not show_all, query=query, family=family if family in dict(instruments.CATEGORIES) else "")
    return render(request, "portal/symbol_mapping.html", {
        "rows": rows[:2500], "total": len(rows), "family": family, "families": instruments.CATEGORIES, "per_lp": totals(rows), "error": error, "show_all": show_all, "q": query,
        "lps": [s.lp_name for s in LPSnapshot.objects.all()], "aliases": SymbolAlias.objects.all(),
        "missing": sum(1 for r in rows if r["missing"])})
