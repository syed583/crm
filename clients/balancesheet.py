"""The A / B balance sheet: every settlement that was done, by itself, split between A-book and B-book.

A settlement lands here the moment it is made (clients/settlement.py), with its account, reference, admin number, the amount added (CR) or
withdrawn (DR), the A-book % typed for it (the rest is B-book) and the account's balance before and after. Nothing here moves money; only the
% of a row can be written or corrected.
"""

from __future__ import annotations

import csv
from decimal import Decimal

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core.parsing import safe_int, spreadsheet_row
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import ServerOperation, TradingAccount, log
from .services import AccountRuleError
from .settlement import RECORDS, _day, percent, settlement_required, split

SHOWN = 500
AMOUNTS = ("cr", "dr", "net", "c_part", "a_part", "b_part", "our_part", "no_pct")


def rows_for(params) -> tuple[list[dict], dict]:
    """The settlements that were done, newest first, for the dates, account and admin picked. Returns (rows, what was picked)."""
    found = ServerOperation.objects.filter(action__in=RECORDS, ok=True).select_related("actor")
    start, end = _day(params.get("from")), _day(params.get("to"))
    find, by = safe_int(params.get("find"), 0, 0), safe_int(params.get("by"), 0, 0)
    if start:
        found = found.filter(at__date__gte=start)
    if end:
        found = found.filter(at__date__lte=end)
    if find:
        found = found.filter(login=find)
    if by:
        found = found.filter(actor_id=by)
    found = list(found.order_by("-at", "-pk"))
    clients = {a.login: a.client for a in TradingAccount.objects.filter(login__in=[o.login for o in found]).select_related("client__user")}
    rows = []
    for o in found:
        way = RECORDS[o.action]
        signed = float(o.amount) * (1 if way == "CR" else -1)
        c_part = None
        if o.a_pct is None:
            a_part, b_part = None, None
        elif o.c_pct is not None:                              # three parts that add up to the amount to the cent: client / partner, A-book (LP), ours
            from .partner_split import divide
            parts = divide(Decimal(str(round(signed, 2))), o.c_pct, o.a_pct, 100 - o.c_pct - o.a_pct)
            c_part, a_part, b_part = float(parts["partner"]), float(parts["a"]), float(parts["b"])
        else:
            a_part, b_part = split(signed, o.a_pct)
        client = clients.get(o.login)
        rows.append({"id": o.pk, "at": o.at, "login": o.login, "client": client.full_name if client else "", "reference": o.reference,
                     "note": o.note, "way": way, "cr": float(o.amount) if way == "CR" else 0.0, "dr": float(o.amount) if way == "DR" else 0.0,
                     "net": signed, "c_pct": o.c_pct, "a_pct": o.a_pct, "b_pct": None if o.a_pct is None else 100 - (o.c_pct or 0) - o.a_pct,
                     "c_part": c_part, "a_part": a_part, "b_part": b_part, "our_part": None if a_part is None else round(a_part + b_part, 2),
                     "before": o.balance_before, "after": o.balance_after, "ticket": o.ticket, "admin": o.actor.pk if o.actor else None,
                     "admin_name": (o.actor.get_full_name() or o.actor.username) if o.actor else ""})
    return rows, {"start": start, "end": end, "find": find or "", "by": by}


def totals_of(rows: list[dict]) -> dict:
    """CR, DR, net and the A / B parts. A row without a % is in CR, DR and net, and its amount is in no_pct, in neither book."""
    out = {key: 0.0 for key in AMOUNTS}
    for r in rows:
        out["cr"] += r["cr"]
        out["dr"] += r["dr"]
        out["net"] += r["net"]
        if r["a_part"] is None:
            out["no_pct"] += r["net"]
        else:
            out["c_part"] += r["c_part"] or 0
            out["a_part"] += r["a_part"]
            out["b_part"] += r["b_part"]
            out["our_part"] += r["our_part"]
    return {key: round(value, 2) for key, value in out.items()}


def by_account(rows: list[dict]) -> list[dict]:
    """One line per account, with the balance MT5 shows now."""
    groups: dict[int, list] = {}
    for r in rows:
        groups.setdefault(r["login"], []).append(r)
    try:
        with get_manager_service() as svc:
            states = svc.account_states(sorted(groups)) if groups else {}
    except ManagerServiceError:
        states = {}
    out = []
    for login, mine in sorted(groups.items()):
        state = states.get(login)
        out.append({"login": login, "client": mine[0]["client"], "entries": len(mine), "balance": round(state.balance, 2) if state else None,
                    **totals_of(mine)})
    return out


def _csv(rows: list[dict]) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="ab-balance-sheet-{timezone.localdate():%Y-%m-%d}.csv"'
    response.write("﻿")                                    # so Excel reads names in any language correctly
    w = csv.writer(response)
    w.writerow(["Date", "Account", "Client", "Reference", "Added (CR)", "Withdrawn (DR)", "Client / partner %", "A-book %", "B-book %", "Client / partner", "A-book", "B-book", "Our sharing (A + B)",
                "Balance before", "Balance after", "Admin number", "Admin", "MT5 deal", "Note"])
    blank_if_none = lambda v: "" if v is None else v                                   # noqa: E731
    for r in reversed(rows):                                    # oldest first, as a ledger reads
        w.writerow(spreadsheet_row([timezone.localtime(r["at"]).strftime("%Y-%m-%d %H:%M"), r["login"], r["client"], r["reference"],
                                    r["cr"] or "", r["dr"] or "", blank_if_none(r["c_pct"]), blank_if_none(r["a_pct"]), blank_if_none(r["b_pct"]),
                                    blank_if_none(r["c_part"]), blank_if_none(r["a_part"]), blank_if_none(r["b_part"]), blank_if_none(r["our_part"]), blank_if_none(r["before"]), blank_if_none(r["after"]), r["admin"] or "",
                                    r["admin_name"], r["ticket"] or "", r["note"]]))
    t = totals_of(rows)
    w.writerow(["TOTAL", f"{len(rows)} settlement(s)", "", "", t["cr"], t["dr"], "", "", "", t["c_part"], t["a_part"], t["b_part"], t["our_part"]])
    w.writerow(["Net (CR - DR)", t["net"]])
    if t["no_pct"]:
        w.writerow(["Without an A-book % (in neither book)", t["no_pct"]])
    return response


@settlement_required
def balance_sheet(request):
    if request.method == "POST":                                # write or correct the A-book % and / or the client / partner % of the ticked rows
        back = redirect(f"{reverse('book_sheet')}?{request.GET.urlencode()}")
        try:
            a_pct, c_pct = percent(request.POST.get("a_pct", "")), percent(request.POST.get("c_pct", ""))
            picked = [safe_int(v, 0, 0) for v in request.POST.getlist("row")]
            if (a_pct is None and c_pct is None) or not picked:
                raise AccountRuleError("Tick at least one row and write the A-book % and / or the client / partner % (0 to 100).")
            changed = list(ServerOperation.objects.filter(pk__in=picked, action__in=RECORDS, ok=True))
            for o in changed:                                   # all rows are checked first: one that would pass 100 % and nothing is changed
                new_a, new_c = (a_pct if a_pct is not None else o.a_pct), (c_pct if c_pct is not None else o.c_pct)
                if new_a is not None and new_c is not None and new_a + new_c > 100:
                    raise AccountRuleError(f"Row #{o.pk} (account {o.login}): client / partner % and A-book % would be more than 100 together. Nothing was changed.")
            for o in changed:
                log("settlement_percent", actor=request.user, request=request,
                    detail=f"#{o.pk} account {o.login}: A % {'none' if o.a_pct is None else o.a_pct} -> {a_pct if a_pct is not None else 'same'}"
                           + (f", client % {'none' if o.c_pct is None else o.c_pct} -> {c_pct}" if c_pct is not None else ""))
                fields = []
                if a_pct is not None:
                    o.a_pct = a_pct
                    fields.append("a_pct")
                if c_pct is not None:
                    o.c_pct = c_pct
                    fields.append("c_pct")
                o.save(update_fields=fields)
            said = " and ".join(([f"A-book {a_pct:f}%"] if a_pct is not None else []) + ([f"client / partner {c_pct:f}%"] if c_pct is not None else []))
            messages.success(request, f"{said} written on {len(changed)} row(s). No money was moved.")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return back

    rows, picked = rows_for(request.GET)
    if request.GET.get("csv"):
        log("balance_sheet_exported", actor=request.user, request=request, detail=f"{len(rows)} settlement(s), {request.GET.urlencode()}"[:250])
        return _csv(rows)
    admins = {o.actor.pk: o.actor for o in ServerOperation.objects.filter(action__in=RECORDS, actor__isnull=False).select_related("actor")}
    export = request.GET.copy()
    export["csv"] = "1"
    return render(request, "staff/balance_sheet.html", {
        "rows": rows[:SHOWN], "count": len(rows), "shown_limit": SHOWN, "totals": totals_of(rows), "accounts": by_account(rows), **picked,
        "admins": sorted(admins.values(), key=lambda u: u.pk), "export_query": export.urlencode()})
