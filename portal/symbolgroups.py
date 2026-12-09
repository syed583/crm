"""Group-wise symbols: for one MT5 group, every symbol it can trade and which instrument it is."""

from __future__ import annotations

import csv

from django.http import HttpResponse
from django.shortcuts import render

from core.decorators import money_role_required
from core.parsing import safe_int, spreadsheet_row
from mt5 import instruments
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group


def rows_for(group_name: str, query: str = "", family: str = "") -> list[dict]:
    """One row per symbol the group can trade."""
    with get_manager_service() as svc:
        symbols = svc.group_symbols(group_name)
    kinds = dict(instruments.CATEGORIES)
    out = []
    for name, (size, currency) in sorted(symbols.items(), key=lambda kv: (instruments.category(instruments.instrument(kv[0])), kv[0])):
        key = instruments.instrument(name)
        fam = instruments.category(key)
        if family and fam != family:
            continue
        if query and query.upper() not in name.upper() and query.upper() not in key:
            continue
        out.append({"symbol": name, "instrument": key, "family": kinds[fam], "size": size, "currency": currency})
    return out


@money_role_required
def symbol_groups(request):
    groups = list(MT5Group.objects.filter(present_in_last_import=True).exclude(name__istartswith="demo").order_by("name"))
    mappings = {m.group_id: m for m in GroupMapping.objects.select_related("product")}
    chosen = next((g for g in groups if g.pk == safe_int(request.GET.get("group"), 0)), None)
    query, family = request.GET.get("q", "").strip(), request.GET.get("type", "")
    rows, error = [], ""
    if chosen is not None:
        try:
            rows = rows_for(chosen.name, query, family if family in dict(instruments.CATEGORIES) else "")
        except ManagerServiceError as exc:
            error = str(exc)
        if request.GET.get("csv") == "1" and not error:
            out = HttpResponse(content_type="text/csv")
            out["Content-Disposition"] = 'attachment; filename="group-symbols.csv"'
            w = csv.writer(out)
            w.writerow(["group", "symbol", "instrument", "type", "contract size", "currency"])
            for r in rows:
                w.writerow(spreadsheet_row([chosen.name, r["symbol"], r["instrument"], r["family"], r["size"], r["currency"]]))
            return out
    return render(request, "portal/symbol_groups.html", {
        "groups": [(g, mappings.get(g.pk), len(g.symbols or [])) for g in groups], "chosen": chosen, "rows": rows, "error": error, "q": query,
        "family": family, "families": instruments.CATEGORIES, "mapping": mappings.get(chosen.pk) if chosen else None})
