"""Partner settlement on the Settlement desk: a partner's trading result for some dates, divided between the partner, the LP and the broker.

The partner is named only by their ID (the IB code). The result is read from the MT5 accounts linked to that ID (closed trading P/L with swap and
commission; deposits and withdrawals are not part of it) or typed. A saved run is kept as it was and never edited: a correction is a new run that
points at the earlier one. No money is moved here. The arithmetic is clients/partner_split.py.
"""

from __future__ import annotations

import csv
import re
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from core.locks import only_one
from core.parsing import safe_int, spreadsheet_row
from core.pdf import text_pdf
from ib.models import IBProfile
from mt5.manager_service import ManagerServiceError
from mt5.period import MAX_DAYS

from .booksheet import account_rows
from .models import PartnerAccount, PartnerSettlement, log
from .partner_split import checked, divide, in_inr, labels, number, shares
from .services import AccountRuleError
from .settlement import _day, settlement_required

SHOWN = 500
MOST_LINKED_AT_ONCE = 200


def find_partner(code: str):
    code = (code or "").strip()
    if not code:
        return None
    return IBProfile.objects.filter(code=code).first() or IBProfile.objects.filter(code__iexact=code).first()


# ---------------------------------------------------------------- the partner's MT5 accounts
def linked(partner) -> list[int]:
    return list(PartnerAccount.objects.filter(partner=partner).values_list("login", flat=True))


def _mt5_accounts() -> dict[int, dict]:
    from .views_staff import _mt5_users_rows
    return {r["login"]: r for r in _mt5_users_rows()["rows"]}


def _usable(row) -> bool:
    from .views_staff import _is_real
    return bool(row) and _is_real(row) and row["currency"] == "USD"


def link_accounts(partner, text: str, *, actor=None, request=None) -> str:
    """Keep these account numbers against the partner ID. All of them or none. Returns a sentence saying what happened."""
    logins = sorted({int(n) for n in re.findall(r"\d+", text or "") if len(n) <= 12})
    if not logins:
        raise AccountRuleError("Write at least one MT5 account number.")
    if len(logins) > MOST_LINKED_AT_ONCE:
        raise AccountRuleError(f"Add at most {MOST_LINKED_AT_ONCE} accounts at a time.")
    known = _mt5_accounts()
    for login in logins:
        if not _usable(known.get(login)):
            raise AccountRuleError(f"Nothing added: {login} is not a real USD account on MT5.")
    with only_one("partner-settlement"):
        for row in PartnerAccount.objects.filter(login__in=logins).exclude(partner=partner).select_related("partner"):
            raise AccountRuleError(f"Nothing added: {row.login} is already linked to partner ID {row.partner.code}.")
        new = [login for login in logins if not PartnerAccount.objects.filter(login=login).exists()]
        PartnerAccount.objects.bulk_create([PartnerAccount(partner=partner, login=login, added_by=actor) for login in new])
    if new:
        log("partner_accounts_linked", actor=actor, request=request, detail=f"{partner.code}: {', '.join(map(str, new))}"[:255])
    return f"{len(new)} account(s) linked to {partner.code}." if new else "Those accounts were linked already."


def unlink_account(partner, login: int, *, actor=None, request=None) -> None:
    removed, _ = PartnerAccount.objects.filter(partner=partner, login=login).delete()
    if removed:
        log("partner_account_unlinked", actor=actor, request=request, detail=f"{partner.code}: {login}")


def result_from_mt5(partner, start: date, end: date, *, fresh: bool = False) -> tuple[Decimal, list[dict]]:
    """(the linked accounts' closed trading P/L for the days, each account's figures)."""
    logins = linked(partner)
    if not logins:
        raise AccountRuleError("No account is linked to this partner ID. Add the account numbers first, or type the result.")
    found = {r["login"]: r for r in account_rows(start, end, logins=set(logins), fresh=fresh)}
    known = _mt5_accounts()
    out = []
    for login in logins:
        r = found.get(login)
        if r is None and not _usable(known.get(login)):
            raise AccountRuleError(f"Linked account {login} is not a real USD account on MT5 now. Remove it, or type the result.")
        # an account that did not exist yet in these days adds nothing
        out.append({"login": login, **{k: (r[k] if r else 0.0) for k in ("opening", "deposits", "withdrawals", "pl", "closing")}, "absent": r is None})
    return sum((Decimal(str(round(a["pl"], 2))) for a in out), Decimal("0.00")), out


# ---------------------------------------------------------------- runs
def current_runs():
    """The runs that count: those no correction has replaced."""
    return PartnerSettlement.objects.filter(corrected_by__isnull=True)


def draft(params, *, fresh: bool = False) -> PartnerSettlement:
    """The run these boxes describe, worked out and checked but not saved."""
    partner = find_partner(params.get("partner"))
    if partner is None:
        raise AccountRuleError("There is no partner with that ID.")
    start, end = _day(params.get("from")), _day(params.get("to"))
    if not start or not end or start > end:
        raise AccountRuleError("Pick the first and the last day of the period.")
    if (end - start).days >= MAX_DAYS:
        raise AccountRuleError(f"A period is at most {MAX_DAYS} days.")
    pcts = shares(params.get("c"), params.get("a"), params.get("b"))

    corrects = None
    if params.get("corrects"):
        corrects = PartnerSettlement.objects.filter(pk=safe_int(params.get("corrects"), 0, 0), partner=partner).first()
        if corrects is None:
            raise AccountRuleError("The run to correct is not one of this partner ID's runs.")
        newer = PartnerSettlement.objects.filter(corrects=corrects).first()
        if newer:
            raise AccountRuleError(f"Run #{corrects.pk} was already corrected by #{newer.pk}. Correct that one.")
    overlap = current_runs().filter(partner=partner, start__lte=end, end__gte=start).exclude(pk=corrects.pk if corrects else 0).first()
    if overlap:
        raise AccountRuleError(f"These days overlap run #{overlap.pk} ({overlap.start:%d %b %Y} to {overlap.end:%d %b %Y}). "
                               "A day is settled once: change the dates, or correct that run.")

    rate = None
    if (params.get("rate") or "").strip():
        rate = number(params.get("rate"), "USD to INR rate", places=Decimal("0.0001"))
        if not 0 < rate < 1_000_000:
            raise AccountRuleError("USD to INR rate: write a rate above zero.")

    source = params.get("source")
    if source == "mt5":
        result, accounts = result_from_mt5(partner, start, end, fresh=fresh)
    elif source == "manual":
        result, accounts = number(params.get("t"), "Net trading result"), []
    else:
        raise AccountRuleError("Choose where the result comes from: MT5 or typed.")

    parts = divide(result, *pcts)
    return PartnerSettlement(partner=partner, partner_code=partner.code, start=start, end=end, c_pct=pcts[0], a_pct=pcts[1], b_pct=pcts[2],
                             t_usd=result, partner_usd=parts["partner"], a_usd=parts["a"], b_usd=parts["b"],
                             check_ok=checked(result, parts, pcts), source=source, accounts=accounts, inr_rate=rate,
                             note=" ".join((params.get("note") or "").split())[:120], corrects=corrects)


def save_run(params, *, actor, request=None) -> PartnerSettlement:
    """Work the run out again and keep it. Refuses when the MT5 figure is no longer the one that was looked at."""
    with only_one("partner-settlement"):
        run = draft(params, fresh=True)
        if run.source == "mt5" and params.get("seen") != str(run.t_usd):
            raise AccountRuleError("The MT5 figure is not the one you looked at. Calculate again, then save.")
        if not run.check_ok:
            raise AccountRuleError("Not saved: the three parts do not add up to the result.")
        run.actor = actor
        run.save()
    log("partner_settlement_saved", actor=actor, request=request,
        detail=f"#{run.pk} {run.partner_code} {run.start} to {run.end} T {run.t_usd}" + (f", corrects #{run.corrects_id}" if run.corrects_id else ""))
    return run


# ---------------------------------------------------------------- showing and exporting
def money(value) -> str:
    return "0.00" if not value else f"{value:+,.2f}"


def balance_sheet(runs) -> dict:
    """The three sections for these runs, and whether they add up to the runs' results."""
    receivable = sum((r.a_usd for r in runs if r.a_usd > 0), Decimal("0"))
    payable = -sum((r.a_usd for r in runs if r.a_usd < 0), Decimal("0"))
    b_net = sum((r.b_usd for r in runs), Decimal("0"))
    partner = sum((r.partner_usd for r in runs), Decimal("0"))
    result = sum((r.t_usd for r in runs), Decimal("0"))
    total = receivable - payable + b_net + partner
    return {"receivable": f"{receivable:,.2f}", "payable": f"{payable:,.2f}", "a_net": money(receivable - payable), "b_net": money(b_net),
            "ours": money(-b_net), "partner": money(partner), "total": money(total), "result": money(result),
            "ok": total == result and all(r.check_ok for r in runs)}


def present(run) -> dict:
    """A run (saved or not) with its amounts written out."""
    parts = {"partner": run.partner_usd, "a": run.a_usd, "b": run.b_usd}
    text = labels(parts)
    inr = None
    if run.inr_rate:
        inr = {key: money(in_inr(value, run.inr_rate)) for key, value in {**parts, "t": run.t_usd}.items()}
        inr["settle"] = f"{in_inr(text['settle_amount'], run.inr_rate):,.2f}"
    replaced = getattr(run, "corrected_by", None) if run.pk else None
    newer = replaced.pk if replaced else None
    return {"run": run, "t": money(run.t_usd), "partner": money(run.partner_usd), "a": money(run.a_usd), "b": money(run.b_usd),
            "total": money(sum(parts.values())), "text": text, "settle_amount": f"{text['settle_amount']:,.2f}", "inr": inr,
            "rate": f"{run.inr_rate.normalize():f}" if run.inr_rate else "", "sheet": balance_sheet([run]), "newer": newer,
            "c_pct": f"{run.c_pct.normalize():f}", "a_pct": f"{run.a_pct.normalize():f}", "b_pct": f"{run.b_pct.normalize():f}",
            "accounts": [{**a, "shown": {k: f"{a[k]:,.2f}" for k in ("opening", "deposits", "withdrawals", "pl", "closing")}} for a in run.accounts]}


CSV_HEADINGS = ["Run", "Saved (UTC)", "Partner ID", "From", "To", "Result T (USD)", "Partner %", "A-book %", "B-book %", "Partner share (USD)",
                "A-book (USD)", "A-book receive/pay", "B-book (USD)", "B-book means", "Check total (USD)", "Check", "Between partner and us",
                "Amount (USD)", "USD to INR", "T (INR)", "Partner share (INR)", "A-book (INR)", "B-book (INR)", "Result from", "Corrects run",
                "Corrected by run", "Note"]


def _csv(rows: list[dict], name: str) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    response.write("﻿")                                     # so Excel reads the file as UTF-8
    w = csv.writer(response)
    w.writerow(CSV_HEADINGS)
    for p in rows:
        r = p["run"]
        total = r.partner_usd + r.a_usd + r.b_usd
        inr = [in_inr(v, r.inr_rate) if r.inr_rate else "" for v in (r.t_usd, r.partner_usd, r.a_usd, r.b_usd)]
        w.writerow(spreadsheet_row([r.pk, r.at.strftime("%Y-%m-%d %H:%M"), r.partner_code, r.start.isoformat(), r.end.isoformat(), r.t_usd,
                                    r.c_pct, r.a_pct, r.b_pct, r.partner_usd, r.a_usd, p["text"]["a"], r.b_usd, p["text"]["b"], total,
                                    "OK" if r.check_ok and total == r.t_usd else "WRONG", p["text"]["settle"], p["text"]["settle_amount"],
                                    p["rate"], *inr, r.get_source_display(), r.corrects_id or "", p["newer"] or "", r.note]))
    return response


def _pdf(rows: list[dict], name: str) -> HttpResponse:
    line = "{:<6}{:<18}{:<24}{:>15}{:>15}{:>15} {:<9}{:>15}{:>15}  {:<5}"
    lines = ["PARTNER SETTLEMENT (amounts in USD, signed from the partner's side: + their side won, - it lost)", "",
             line.format("Run", "Partner ID", "Period", "Result T", "Partner share", "A-book", "with LP", "B-book", "Check total", "Check"), "-" * 140]
    for p in rows:
        r = p["run"]
        way = "receive" if r.a_usd > 0 else "pay" if r.a_usd < 0 else "-"
        lines.append(line.format(f"#{r.pk}", r.partner_code, f"{r.start:%d %b %y} - {r.end:%d %b %y}", p["t"], p["partner"], p["a"], way, p["b"],
                                 p["total"], "OK" if p["sheet"]["ok"] else "WRONG"))
        lines.append(f"      split {p['c_pct']} / {p['a_pct']} / {p['b_pct']} (partner / A-book / B-book). {p['text']['settle']}: {p['settle_amount']} USD."
                     + (f" Corrects #{r.corrects_id}." if r.corrects_id else "") + (f" REPLACED by #{p['newer']}." if p["newer"] else ""))
        if p["inr"]:
            lines.append(f"      INR at {p['rate']}: result {p['inr']['t']}, partner {p['inr']['partner']}, A-book {p['inr']['a']}, B-book {p['inr']['b']}")
        if len(rows) == 1:
            lines += ["", f"B-book: {p['text']['b']}", f"A-book: {p['text']['a']}", f"Result from: {r.get_source_display()}"
                      + (f"   Note: {r.note}" if r.note else "")]
            lines += [f"  account {a['login']}: closed P/L {a['shown']['pl']}" for a in p["accounts"]]
    s = balance_sheet([p["run"] for p in rows if not p["newer"]])
    lines += ["", "BALANCE SHEET (runs that have not been replaced)",
              f"A-book: receivable from LP {s['receivable']}   payable to LP {s['payable']}   net {s['a_net']}",
              f"B-book: amount {s['b_net']}   our own net P&L {s['ours']}",
              f"Partner: net {s['partner']}",
              f"A-book net + B-book + partner = {s['total']}   results total = {s['result']}   {'OK' if s['ok'] else 'WRONG'}"]
    response = HttpResponse(text_pdf(lines), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
    return response


def _export(request, runs, name: str):
    kind = request.GET.get("export")
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", name)
    log("partner_settlement_exported", actor=request.user, request=request, detail=f"{name} {kind}"[:255])
    return (_pdf if kind == "pdf" else _csv)([present(r) for r in runs], name)


# ---------------------------------------------------------------- pages
BOXES = ("from", "to", "c", "a", "b", "source", "t", "rate", "note", "corrects")


def _boxes(params, partner) -> dict:
    """What the form shows: what was sent, else the run being corrected, else the partner ID's last split and the days after its last run."""
    sent = {k: (params.get(k) or "").strip() for k in BOXES}
    if params.get("calc") or partner is None:
        return sent
    fixing = PartnerSettlement.objects.filter(pk=safe_int(sent["corrects"], 0, 0), partner=partner).first()
    last = fixing or current_runs().filter(partner=partner).order_by("-end", "-pk").first()
    yesterday = timezone.now().date() - timedelta(days=1)
    start = fixing.start if fixing else last.end + timedelta(days=1) if last else yesterday.replace(day=1)
    end = fixing.end if fixing else max(yesterday, start)
    out = {**sent, "from": start.isoformat(), "to": end.isoformat(), "source": "mt5" if linked(partner) else "manual"}
    if last:
        out.update(c=f"{last.c_pct.normalize():f}", a=f"{last.a_pct.normalize():f}", b=f"{last.b_pct.normalize():f}")
    if fixing:
        out.update(source=fixing.source, t=str(fixing.t_usd) if fixing.source == "manual" else "",
                   rate=f"{fixing.inr_rate.normalize():f}" if fixing.inr_rate else "", note=fixing.note)
    return out


@settlement_required
def page(request):
    params = request.POST if request.method == "POST" else request.GET
    partner = find_partner(params.get("partner"))

    if request.method == "POST":
        do = request.POST.get("do")
        back = f"{reverse('partner_settlement')}?{urlencode({'partner': partner.code if partner else ''})}"
        try:
            if partner is None:
                raise AccountRuleError("There is no partner with that ID.")
            if do == "link":
                messages.success(request, link_accounts(partner, request.POST.get("accounts", ""), actor=request.user, request=request))
            elif do == "unlink":
                unlink_account(partner, safe_int(request.POST.get("login"), 0, 0), actor=request.user, request=request)
                messages.success(request, "Account removed from this partner ID. Saved runs keep their figures.")
            elif do == "save":
                run = save_run(request.POST, actor=request.user, request=request)
                messages.success(request, f"Run #{run.pk} saved.")
                return redirect("partner_settlement_run", pk=run.pk)
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
        return redirect(back)

    runs = PartnerSettlement.objects.select_related("actor", "corrected_by")
    if partner:
        runs = runs.filter(partner=partner)
    if request.GET.get("export"):
        return _export(request, runs, f"partner-settlement-{partner.code if partner else 'all'}")

    result, error = None, ""
    if params.get("partner") and partner is None:
        error = "There is no partner with that ID."
    elif partner and params.get("calc"):
        try:
            result = present(draft(params))
        except (AccountRuleError, ManagerServiceError) as exc:
            error = str(exc)
    boxes = _boxes(params, partner)
    shown = [present(r) for r in runs[:SHOWN]]
    return render(request, "staff/partner_settlement.html", {
        "partner": partner, "typed": (params.get("partner") or "").strip(), "codes": IBProfile.objects.order_by("code").values_list("code", flat=True),
        "accounts": linked(partner) if partner else [], "boxes": boxes, "result": result, "error": error, "runs": shown,
        "sheet": balance_sheet([r for r in runs.filter(corrected_by__isnull=True)]) if shown else None,
        "export": urlencode({"partner": partner.code}) if partner else ""})


@settlement_required
def saved_run(request, pk: int):
    run = get_object_or_404(PartnerSettlement.objects.select_related("actor", "corrected_by"), pk=pk)
    if request.GET.get("export"):
        return _export(request, [run], f"partner-settlement-{run.partner_code}-{run.pk}")
    return render(request, "staff/partner_settlement_run.html", {
        "result": present(run), "correct": urlencode({"partner": run.partner_code, "corrects": run.pk})})
