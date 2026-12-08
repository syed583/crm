"""Book check: how much of each group's trading was hedged with a liquidity provider (gateway on the deal) over a period.

A-book deals carry the gateway / external ticket of the LP; B-book deals are executed by the server and carry none.
Suggested book: A-book at 90% or more hedged, B-book at 10% or less, Mixed in between. The owner applies suggestions explicitly.
"""

from __future__ import annotations

import time

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from core.parsing import safe_int
from clients.models import log
from core.decorators import money_role_required
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group

from . import bridge


def suggest(pct: float | None) -> str:
    if pct is None:
        return ""
    if pct >= 90:
        return "A"
    if pct <= 10:
        return "B"
    return "mixed"


def check_groups(days: int = 90, only_with_accounts: bool = True) -> dict:
    out = {"days": days, "rows": [], "error": "", "gateways": {}}
    now = int(time.time())
    frm = now - days * 86400
    mappings = {m.group_id: m for m in GroupMapping.objects.select_related("group")}
    groups = MT5Group.objects.filter(present_in_last_import=True)
    if only_with_accounts:
        groups = groups.filter(account_count__gt=0)
    try:
        with get_manager_service() as svc:
            found, out["bridge_error"] = bridge.load(svc.server_time(), max(frm, now - 93 * 86400))
            for g in groups.order_by("name"):
                m = mappings.get(g.pk)
                deals = [d for d in svc.deals_in_group(g.name, frm, now + 86400) if d.action in (0, 1)]
                if found is not None:
                    bridge.apply(deals, found)
                hedged = [d for d in deals if d.hedged]
                for d in hedged:
                    name = d.gateway or "(external ticket only)"
                    out["gateways"][name] = out["gateways"].get(name, 0) + 1
                pct = round(100.0 * len(hedged) / len(deals), 1) if deals else None
                out["rows"].append({"group": g.name, "mapping_id": m.pk if m else None, "accounts": g.account_count,
                                    "book": (m.get_book_display() if m and m.book else "not set") if m else "not set", "book_code": m.book if m else "",
                                    "kind": m.get_kind_display() if m else "", "trades": len(deals), "hedged": len(hedged), "pct": pct,
                                    "traders": len({d.ticket and getattr(d, "login", 0) for d in deals}) if False else None,
                                    "suggest": suggest(pct), "lots": round(sum(d.volume_lots for d in deals), 2)})
    except ManagerServiceError as exc:
        out["error"] = str(exc)
    for r in out["rows"]:
        r["differs"] = bool(r["suggest"]) and r["suggest"] != (r["book_code"] or "")
    out["rows"].sort(key=lambda r: (-r["trades"], r["group"]))
    return out


@money_role_required
def book_check(request):
    days = min(safe_int(request.GET.get("days"), 90, 1), 3650)
    result = check_groups(days=days) if request.GET.get("run") == "1" else None
    return render(request, "portal/book_check.html", {"result": result, "days": days})


@money_role_required
@require_POST
def book_apply(request):
    """Apply the suggested book to the selected groups (checkboxes), or to all rows with a suggestion."""
    ids = request.POST.getlist("mapping_id")
    applied = 0
    for raw in ids:
        try:
            mid, code = raw.split(":")
            m = GroupMapping.objects.get(pk=int(mid))
        except (ValueError, GroupMapping.DoesNotExist):
            continue
        if code not in ("A", "B", "mixed"):
            continue
        m.book, m.updated_by = code, request.user
        m.save(update_fields=["book", "updated_by", "updated_at"])
        applied += 1
    log("book_check_applied", actor=request.user, request=request, detail=f"{applied} groups set from hedge ratios")
    messages.success(request, f"Book set on {applied} group(s) from their hedge ratio.")
    return redirect(request.POST.get("next") or "book_check")
