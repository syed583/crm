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


def _server_counts() -> tuple[dict, str]:
    """{group name: accounts on the MT5 server}. The server is read through the same one-minute cache as the All MT5 accounts page."""
    from collections import Counter
    from clients.views_staff import _mt5_users_rows
    try:
        return dict(Counter(r["group"] for r in _mt5_users_rows()["rows"])), ""
    except ManagerServiceError as exc:
        return {}, str(exc)


def mapping_check(groups, mappings, counts) -> list[dict]:
    """What is wrong with how groups are set up, in plain words. Empty means everything checked is fine."""
    issues = []
    bs = chr(92)
    unmapped = [(g.name, counts[g.name]) for g in groups if counts.get(g.name) and (mappings.get(g.pk) is None or mappings[g.pk].kind == "unassigned")]
    if unmapped:
        issues.append({"title": f"{sum(n for _, n in unmapped)} accounts sit in {len(unmapped)} group(s) that are not set up",
                       "help": "They are not counted as real or demo, so reports and Live P/L leave them out. Set the kind in Group mapping.", "items": [f"{n}  {name}" for name, n in unmapped[:8]]})
    odd = [g.name for g in groups if mappings.get(g.pk) is not None and g.name.split(bs)[0].lower().startswith("demo") and mappings[g.pk].kind != "demo"]
    odd += [g.name for g in groups if mappings.get(g.pk) is not None and g.name.split(bs)[0].lower().startswith("real") and mappings[g.pk].kind == "demo"]
    if odd:
        issues.append({"title": f"{len(odd)} group(s) whose kind does not match their name", "help": "A group named demo is set as real, or a real one as demo. Check each in Group mapping.", "items": odd[:8]})
    open_no_type = [g.name for g in groups if mappings.get(g.pk) is not None and mappings[g.pk].kind in ("live", "demo") and mappings[g.pk].open_for_new_accounts and mappings[g.pk].product_id is None]
    if open_no_type:
        issues.append({"title": f"{len(open_no_type)} group(s) are open for new accounts but have no account type", "help": "Clients would not see a name or conditions for them. Pick an account type in Group mapping.", "items": open_no_type[:8]})
    gone = [g.name for g in groups if not g.present_in_last_import and mappings.get(g.pk) is not None and mappings[g.pk].open_for_new_accounts]
    if gone:
        issues.append({"title": f"{len(gone)} open group(s) are no longer on the MT5 server", "help": "New accounts cannot be opened in them. Close them in Group mapping or run an import.", "items": gone[:8]})
    return issues


@money_role_required
def symbol_groups(request):
    from django.db.models import Count
    from django.shortcuts import redirect
    from django.urls import reverse
    groups = list(MT5Group.objects.filter(present_in_last_import=True).exclude(name__istartswith="demo").annotate(crm_count=Count("accounts")).order_by("name"))
    all_groups = list(MT5Group.objects.annotate(crm_count=Count("accounts")).order_by("name"))
    mappings = {m.group_id: m for m in GroupMapping.objects.select_related("product")}
    chosen = next((g for g in all_groups if g.pk == safe_int(request.GET.get("group"), 0)), None)
    query, family = request.GET.get("q", "").strip(), request.GET.get("type", "")
    find = (request.GET.get("find") or "").strip()[:60]
    kind, used = request.GET.get("kind", ""), request.GET.get("used") == "1"
    rows, error, found = [], "", None
    if chosen is None and find.isdigit():        # an account number: open the group it trades in
        try:
            with get_manager_service() as svc:
                info = svc.user_info(int(find))
        except ManagerServiceError as exc:
            info, error = None, f"Could not read the account: {exc}"
        if info is not None:
            target = next((g for g in all_groups if g.name == info.group), None)
            if target is not None:
                return redirect(f"{reverse('symbol_groups')}?group={target.pk}&login={info.login}")
            error = f"Account {find} is in {info.group}, which the CRM does not know yet. Run an import under MT5 groups."
        elif not error:
            error = f"MT5 has no account number {find}."
    if chosen is not None and request.GET.get("login", "").isdigit():
        try:
            with get_manager_service() as svc:
                who = svc.user_info(int(request.GET["login"]))
            if who is not None and who.group == chosen.name:
                found = {"login": who.login, "name": who.name}
        except ManagerServiceError:
            found = None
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
    counts, count_error = _server_counts()
    table = []
    if chosen is None:
        text = find.lower() if find and not find.isdigit() else ""
        for g in groups:
            m = mappings.get(g.pk)
            state = (m.kind if m is not None else "unassigned")
            if text and text not in g.name.lower():
                continue
            if kind and ((kind == "unassigned" and state != "unassigned") or (kind != "unassigned" and state != kind)):
                continue
            on_server = counts.get(g.name, 0)
            if used and not (on_server or g.crm_count):
                continue
            table.append({"g": g, "m": m, "state": state, "on_server": on_server, "crm": g.crm_count})
        table.sort(key=lambda r: (-r["on_server"], r["g"].name))
    return render(request, "portal/symbol_groups.html", {
        "table": table, "total_groups": len(groups), "chosen": chosen, "rows": rows, "error": error, "q": query, "find": find, "kind": kind, "used": used, "found": found,
        "kinds": [("live", "Real"), ("demo", "Demo"), ("coverage", "Coverage"), ("internal", "Internal / test"), ("unassigned", "Not set up")],
        "groups": [(g, mappings.get(g.pk), 0) for g in groups], "count_error": count_error,
        "checks": mapping_check(all_groups, mappings, counts) if counts else [],
        "family": family, "families": instruments.CATEGORIES, "mapping": mappings.get(chosen.pk) if chosen else None})
