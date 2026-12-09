"""Group-wise symbol mapping: for one MT5 group, every symbol it trades, which instrument it is, and its name at each LP."""

from __future__ import annotations

import csv
from collections import defaultdict

from django.http import HttpResponse
from django.shortcuts import render

from core.decorators import money_role_required
from core.parsing import safe_int, spreadsheet_row
from mt5 import instruments
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group

from .models import LPSnapshot
from .symbolmap import load_overrides


def rows_for(group_name: str, query: str = "", family: str = "") -> tuple[list[dict], list[str]]:
    """One row per symbol the group can trade, with the same instrument's name at every LP."""
    with get_manager_service() as svc:
        symbols = svc.group_symbols(group_name)
    snapshots = list(LPSnapshot.objects.all())
    ours = defaultdict(list)
    for name, (size, currency) in symbols.items():
        ours[instruments.instrument(name)].append((name, size))
    lp_names = defaultdict(lambda: defaultdict(list))
    for snap in snapshots:
        for symbol in {**snap.offered, **snap.symbols}:
            key = instruments.match_to(symbol, ours)
            if key in ours:
                lp_names[key][snap.lp_name].append(symbol)
    kinds = dict(instruments.CATEGORIES)
    out = []
    for name, (size, currency) in sorted(symbols.items(), key=lambda kv: (instruments.category(instruments.instrument(kv[0])), kv[0])):
        key = instruments.instrument(name)
        fam = instruments.category(key)
        if family and fam != family:
            continue
        if query and query.upper() not in name.upper() and query.upper() not in key:
            continue
        out.append({"symbol": name, "instrument": key, "family": kinds[fam], "size": size, "currency": currency,
                    "lps": [(snap.lp_name, sorted(lp_names[key].get(snap.lp_name, []))) for snap in snapshots]})
    return out, [s.lp_name for s in snapshots]


@money_role_required
def symbol_groups(request):
    load_overrides()
    groups = list(MT5Group.objects.filter(present_in_last_import=True).exclude(name__istartswith="demo").order_by("name"))
    mappings = {m.group_id: m for m in GroupMapping.objects.select_related("product")}
    chosen = next((g for g in groups if g.pk == safe_int(request.GET.get("group"), 0)), None)
    query, family = request.GET.get("q", "").strip(), request.GET.get("type", "")
    rows, lps, error = [], [], ""
    if chosen is not None:
        try:
            rows, lps = rows_for(chosen.name, query, family if family in dict(instruments.CATEGORIES) else "")
        except ManagerServiceError as exc:
            error = str(exc)
        if request.GET.get("csv") == "1" and not error:
            out = HttpResponse(content_type="text/csv")
            out["Content-Disposition"] = 'attachment; filename="group-symbols.csv"'
            w = csv.writer(out)
            w.writerow(["group", "symbol", "instrument", "type", "contract size", "currency"] + lps)
            for r in rows:
                w.writerow(spreadsheet_row([chosen.name, r["symbol"], r["instrument"], r["family"], r["size"], r["currency"]] + [" ".join(found) for _, found in r["lps"]]))
            return out
    return render(request, "portal/symbol_groups.html", {
        "groups": [(g, mappings.get(g.pk), len(g.symbols or [])) for g in groups], "chosen": chosen, "rows": rows, "lps": lps, "error": error, "q": query,
        "family": family, "families": instruments.CATEGORIES, "mapping": mappings.get(chosen.pk) if chosen else None})
