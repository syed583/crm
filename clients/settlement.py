"""Settlement: add or withdraw a client's funds. Only the Owner and the people the Owner ticked for Settlement may open it.

Each movement carries the settlement reference and the number of the admin who made it: "Settlement CR by #7 <reference>" when money is
added, "Settlement DR by #7 <reference>" when it is withdrawn. That text is written on the MT5 deal (MT5 keeps its first 31 characters) and in
the CRM's records. The money checks are the account desk's own (clients/desk.py): never more out than is free, one form does one movement.
"""

from __future__ import annotations

import secrets
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db.models import Sum
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core.locks import only_one
from core.models import can_settle
from core.parsing import safe_int
from mt5.manager_service import ManagerServiceError, get_manager_service

from .desk import _amount, move_money
from .models import ServerOperation, TradingAccount, log
from .services import AccountRuleError

# what the form offers: the account desk's action, and the letters written in the reference
WAYS = {"cr": ("add_balance", "CR", "Add funds (CR)"), "dr": ("remove_balance", "DR", "Withdraw funds (DR)")}
RECORDS = {"settle_cr": "CR", "settle_dr": "DR"}            # ServerOperation.action of a settlement
NONCE = "settle_nonce"
SHEET_NONCE = "settle_sheet_nonce"            # one number for the whole entry sheet: sending it twice never repeats the money movements
MOST_ROWS = 40
SHEET_FIELDS = ("login", "way", "amount", "c_pct", "a_pct", "reference", "note", "group", "name", "pl", "pl_from", "pl_to", "bal", "close")      # the last five are only carried along so the sheet comes back as it was
MOST_REFERENCE = 80
SHOWN = 500


def settlement_required(view):
    """Only the desk's own login. Anyone else, also a logged-in CRM user, is shown the desk's login page and nothing is done."""
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not can_settle(request.user):
            return redirect_to_login(request.get_full_path(), reverse("settlement_login"))
        return view(request, *args, **kwargs)
    return inner


def percent(text: str):
    """0 to 100 with up to two decimals, or None for an empty box."""
    text = (text or "").strip().replace("%", "")
    if not text:
        return None
    try:
        value = Decimal(text).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise AccountRuleError(f"'{text[:20]}' is not a percentage. Write a number from 0 to 100.")
    if not value.is_finite() or not 0 <= value <= 100:
        raise AccountRuleError("A percentage is from 0 to 100.")
    return value


def split(amount, a_pct: Decimal) -> tuple[float, float]:
    """(A-book part, B-book part) of an amount. The two always add up to it, to the cent."""
    whole = Decimal(str(round(float(amount), 2))).quantize(Decimal("0.01"))
    a = (whole * a_pct / 100).quantize(Decimal("0.01"))
    return float(a), float(whole - a)


def settle(login: int, way: str, amount: Decimal, *, a_pct: Decimal | None, reference: str, note: str, actor, request=None, c_pct: Decimal | None = None) -> str:
    """Add (cr) or withdraw (dr) funds on one MT5 login, keep its A-book % and record who did it. Returns a sentence saying what happened."""
    if way not in WAYS:
        raise AccountRuleError("Choose whether to add or withdraw.")
    action, code, _ = WAYS[way]
    reference = " ".join(reference.split())[:MOST_REFERENCE]
    if not reference:
        raise AccountRuleError("Write the settlement reference.")
    if a_pct is None:
        raise AccountRuleError("Write the A-book % (0 when all of it is B-book).")
    if c_pct is not None and c_pct + a_pct > 100:
        raise AccountRuleError("Client / partner % and A-book % together cannot be more than 100.")
    text = f"Settlement {code} by #{actor.pk} {reference}"
    with only_one(f"settle-{login}"):                        # two withdrawals at once must not both pass the balance check
        done = move_money(login, action, amount, reference=text, note=note, method="internal", actor=actor, request=request,
                          comment=text[:31], record=f"settle_{way}", a_pct=a_pct, c_pct=c_pct)
    log("settlement", actor=actor, request=request, detail=f"{login} {code} {amount} client {'-' if c_pct is None else c_pct}% A {a_pct}% ref {reference}"[:255])
    return f"{done} Reference on it: {text}. It is on the A / B balance sheet."


def _day(text):
    try:
        return date.fromisoformat((text or "").strip())
    except ValueError:
        return None


def _account(login: int) -> dict:
    """What the page shows about a login before money is moved."""
    with get_manager_service() as svc:
        info = svc.user_info(login)
        if info is None:
            return {"error": f"The MT5 server has no account {login}."}
        state = svc.account_state(login)
    record = TradingAccount.objects.filter(login=login).select_related("client__user").first()
    return {"info": info, "state": state, "client": record.client if record else None,
            "free": max(min(state.balance, state.margin_free), 0), "demo": info.group.lower().startswith("demo")}


def _history(params) -> dict:
    rows = ServerOperation.objects.filter(action__in=RECORDS).select_related("actor")
    start, end = _day(params.get("from")), _day(params.get("to"))
    find, by = safe_int(params.get("find"), 0, 0), safe_int(params.get("by"), 0, 0)
    if start:
        rows = rows.filter(at__date__gte=start)
    if end:
        rows = rows.filter(at__date__lte=end)
    if find:
        rows = rows.filter(login=find)
    admins = {o.actor.pk: o.actor for o in ServerOperation.objects.filter(action__in=RECORDS, actor__isnull=False).select_related("actor")}
    if by:
        rows = rows.filter(actor_id=by)
    totals = {code: rows.filter(ok=True, action=action).aggregate(s=Sum("amount"))["s"] or Decimal("0") for action, code in RECORDS.items()}
    count = rows.count()
    shown = list(rows[:SHOWN])
    clients = {a.login: a.client for a in TradingAccount.objects.filter(login__in=[o.login for o in shown]).select_related("client__user")}
    for o in shown:
        o.way, o.client = RECORDS[o.action], clients.get(o.login)
    return {"rows": shown, "count": count, "start": start, "end": end, "find": find or "", "by": by,
            "admins": sorted(admins.values(), key=lambda u: u.pk), "total_cr": totals["CR"], "total_dr": totals["DR"],
            "net": totals["CR"] - totals["DR"]}


def parse_sheet(post) -> list[dict]:
    """The rows of the entry sheet as typed. All of them are checked before any money moves: one wrong row and nothing is done."""
    cols = {k: post.getlist(k) for k in SHEET_FIELDS}
    count = len(cols["login"])
    if not count:
        raise AccountRuleError("The sheet is empty. Add an account to it first.")
    if count > MOST_ROWS:
        raise AccountRuleError(f"At most {MOST_ROWS} rows in one sheet.")
    rows, problems = [], []
    for i in range(count):
        typed = {k: (cols[k][i] if i < len(cols[k]) else "").strip() for k in SHEET_FIELDS}
        row = dict(typed, number=i + 1, login_n=safe_int(typed["login"], 0, 0))
        try:
            if not row["login_n"]:
                raise AccountRuleError("Write the MT5 account number.")
            if typed["way"] not in WAYS:
                raise AccountRuleError("Choose add (CR) or withdraw (DR).")
            row["amount_n"] = _amount(typed["amount"])
            if row["amount_n"] <= 0:
                raise AccountRuleError("The amount must be more than 0.")
            row["a_pct_n"] = percent(typed["a_pct"])
            if row["a_pct_n"] is None:
                raise AccountRuleError("Write the A-book % (0 when all of it is B-book).")
            row["c_pct_n"] = percent(typed["c_pct"])
            if row["c_pct_n"] is not None and row["c_pct_n"] + row["a_pct_n"] > 100:
                raise AccountRuleError("Client / partner % and A-book % together cannot be more than 100.")
            if not " ".join(typed["reference"].split()):
                raise AccountRuleError("Write the settlement reference.")
        except AccountRuleError as exc:
            problems.append(f"Row {i + 1} (account {typed['login'] or '?'}): {exc}")
        rows.append(row)
    if problems:
        raise AccountRuleError("Nothing was done. " + " ".join(problems))
    return rows


def run_sheet(rows: list[dict], *, actor, request=None) -> list[dict]:
    """Do the rows one after the other, each through the same settle() as the single form (same checks, same record). A row that fails does not stop
    the others; every row says what happened."""
    out = []
    for row in rows:
        try:
            text, ok = settle(row["login_n"], row["way"], row["amount_n"], a_pct=row["a_pct_n"], reference=row["reference"], note=row["note"],
                              actor=actor, request=request, c_pct=row["c_pct_n"]), True
        except (AccountRuleError, ValueError) as exc:
            text, ok = str(exc), False
        except ManagerServiceError as exc:
            text, ok = f"MT5 refused it: {exc}", False
        out.append({"row": row, "ok": ok, "text": text})
    return out


def _typed(row: dict) -> dict:
    return {k: str(row.get(k, ""))[:300] for k in SHEET_FIELDS}


def posted_rows(post) -> list[dict]:
    """The rows of a posted sheet exactly as typed (strings), at most MOST_ROWS."""
    cols = {k: post.getlist(k) for k in SHEET_FIELDS}
    return [_typed({k: (cols[k][i] if i < len(cols[k]) else "") for k in SHEET_FIELDS}) for i in range(min(len(cols["login"]), MOST_ROWS))]


def load_draft() -> list[dict]:
    """The rows of the entry sheet as they were last saved (the same for everyone at the desk and after a reload)."""
    from .models import SheetDraft
    draft = SheetDraft.objects.filter(pk=1).first()
    rows = draft.rows if draft and isinstance(draft.rows, list) else []
    return [_typed(r) for r in rows if isinstance(r, dict)][:MOST_ROWS]


def save_draft(rows: list[dict], user) -> list[dict]:
    """Keeps these rows as the entry sheet. A login is on it once; at most MOST_ROWS rows. Returns what was kept."""
    from .models import SheetDraft
    seen, kept = set(), []
    for r in rows:
        r = _typed(r) if isinstance(r, dict) else None
        if r and r["login"] and r["login"] not in seen and len(kept) < MOST_ROWS:
            seen.add(r["login"])
            kept.append(r)
    SheetDraft.objects.update_or_create(pk=1, defaults={"rows": kept, "updated_by": user})
    return kept


def _after_send(posted: list[dict], keep: set, user, present: set | None = None) -> None:
    """The saved sheet after some of its rows were sent: the rows that were not sent stay as they were, and of the sent ones only those in `keep` stay (as typed).
    `present` (when the page says which accounts were on its sheet) drops the rows the desk took off the sheet a moment before sending."""
    posted_by = {r["login"]: r for r in posted}
    old = [r for r in load_draft() if present is None or r["login"] in present or r["login"] in posted_by]
    out = [posted_by[r["login"]] if r["login"] in posted_by and r["login"] in keep else r for r in old if r["login"] not in posted_by or r["login"] in keep]
    out += [r for r in posted if r["login"] in keep and r["login"] not in {o["login"] for o in old}]
    save_draft(out, user)


@settlement_required
def settlement_sheet_save(request):
    """The page saves the sheet here every time it changes (JSON: {"rows": [...]}). Nothing is sent to MT5."""
    import json
    if request.method != "POST":
        return JsonResponse({"ok": False}, status=405)
    try:
        rows = json.loads(request.body or b"{}").get("rows", [])
    except (ValueError, AttributeError):
        return JsonResponse({"ok": False, "error": "Could not read the sheet."}, status=400)
    if not isinstance(rows, list):
        return JsonResponse({"ok": False, "error": "Could not read the sheet."}, status=400)
    return JsonResponse({"ok": True, "count": len(save_draft(rows, request.user))})


@settlement_required
def settlement_sheet(request):
    """The entry sheet is sent here: many accounts, from any groups, in one go."""
    if request.method != "POST":
        return redirect("settlement")
    back = redirect("settlement")
    if not settings.SETTLEMENT_LIVE:
        messages.error(request, "Settlement is switched off for now: this desk is read only. Nothing was done.")
        return back
    nonce = request.POST.get("nonce", "")
    if not nonce or request.session.pop(SHEET_NONCE, None) != nonce:
        messages.error(request, "That sheet was already sent or the page is out of date. Nothing was done; check the history, then fill the sheet again.")
        return back
    posted = posted_rows(request.POST)
    present = {x.strip() for x in request.POST["sheet_logins"].split(",")} if "sheet_logins" in request.POST else None
    try:
        rows = parse_sheet(request.POST)
    except AccountRuleError as exc:
        messages.error(request, str(exc))
        _after_send(posted, {r["login"] for r in posted}, request.user, present)           # nothing was done: what was typed is kept
        return back
    results = run_sheet(rows, actor=request.user, request=request)
    for r in results:
        line = f"Row {r['row']['number']}, account {r['row']['login_n']}: {r['text']}"
        (messages.success if r["ok"] else messages.error)(request, line)
    worked = sum(1 for r in results if r["ok"])
    log("settlement_sheet", actor=request.user, request=request, detail=f"{worked} of {len(results)} rows worked")
    failed = {str(r["row"]["login_n"]) for r in results if not r["ok"]}
    _after_send(posted, failed, request.user, present)                                      # the rows that worked leave the saved sheet, the others stay
    if failed:
        messages.error(request, f"{worked} of {len(results)} rows worked. The {len(failed)} that did not are still on the sheet: nothing was done for them. Do not send the rows that worked again.")
    else:
        messages.success(request, f"All {len(results)} rows worked. They are in the history below and on the A / B balance sheet.")
    return back


def _sheet_for(request, params):
    """The Group sheet for ?group=&gfrom=&gto=&pct= (read only). (sheet, error sentence)."""
    from . import group_settlement, group_sheet
    group = (params.get("group") or "").strip()
    if not group:
        return None, "Choose a group."
    start, end, problem = group_settlement.parse_dates(params.get("gfrom"), params.get("gto"), timezone.localdate())
    if problem:
        return None, problem
    try:
        sheet = group_sheet.build(group, start, end, params.get("pct"))
    except ManagerServiceError as exc:
        return None, f"MT5 could not be read: {exc}"
    return (None, sheet["error"]) if sheet.get("error") else (sheet, "")


@settlement_required
def settlement_group_sheet(request):
    """The Group sheet as JSON (read only): every account of the group with its profit and loss, deposit and the sharing columns."""
    from . import group_sheet
    sheet, error = _sheet_for(request, request.GET)
    return JsonResponse({"error": error} if error else group_sheet.as_json(sheet))


@settlement_required
def settlement_group_sheet_save(request):
    """Save: keeps a copy of the sheet as it is now (group, dates, our sharing %, rows, totals, who and when). It settles nothing and moves nothing."""
    from . import group_sheet
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "Use the Save button."}, status=405)
    sheet, error = _sheet_for(request, request.POST)
    if error:
        return JsonResponse({"ok": False, "error": error})
    snap = group_sheet.save_snapshot(sheet, request.user)
    log("group_sheet_save", actor=request.user, request=request, detail=f"{snap.group_name} {snap.start} to {snap.end}, {len(snap.rows)} accounts")
    return JsonResponse({"ok": True, "id": snap.pk, "group": snap.group_name, "saved": timezone.localtime(snap.created_at).strftime("%Y-%m-%d %H:%M"), "accounts": len(snap.rows)})


@settlement_required
def settlement_overview(request):
    """The overview of all groups as JSON (read only): one line per live group with accounts, and the total."""
    from . import group_settlement, group_sheet
    start, end, problem = group_settlement.parse_dates(request.GET.get("gfrom"), request.GET.get("gto"), timezone.localdate())
    if problem:
        return JsonResponse({"error": problem})
    try:
        return JsonResponse(group_sheet.overview_json(group_sheet.overview(start, end)))
    except ManagerServiceError as exc:
        return JsonResponse({"error": f"MT5 could not be read: {exc}"})


@settlement_required
def settlement_overview_xlsx(request):
    """The overview of all groups as an Excel file."""
    import os
    import tempfile
    from django.http import HttpResponse
    from . import group_settlement, group_sheet
    start, end, problem = group_settlement.parse_dates(request.GET.get("gfrom"), request.GET.get("gto"), timezone.localdate())
    try:
        data = {"error": problem} if problem else group_sheet.overview(start, end)
    except ManagerServiceError as exc:
        data = {"error": f"MT5 could not be read: {exc}"}
    if data.get("error"):
        messages.error(request, data["error"])
        return redirect("settlement")
    fd, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    try:
        group_sheet.write_overview_workbook(data, path)
        body = open(path, "rb").read()
    finally:
        os.unlink(path)
    response = HttpResponse(body, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="all-groups-{start}-{end}.xlsx"'
    return response


@settlement_required
def settlement_saved_sheet(request):
    """THE saved sheet as JSON: every saved group together, with a total for each group and for all of them. Read only."""
    from . import group_sheet
    return JsonResponse(group_sheet.saved_json(group_sheet.saved_sheet()))


@settlement_required
def settlement_saved_sheet_change(request):
    """Edits the saved sheet: take an account out of a group, take a whole group out, or change a group's sharing %. It only edits the saved copy: nothing
    is settled or sent, and MT5 is not read. Gives back the saved sheet."""
    from . import group_sheet
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "Use the buttons on the sheet."}, status=405)
    what, group = request.POST.get("what", ""), (request.POST.get("group") or "").strip()
    error = ""
    if what == "remove_account":
        if group_sheet.remove_account(group, request.POST.get("login", "")):
            log("saved_sheet_remove_account", actor=request.user, request=request, detail=f"{group} {request.POST.get('login', '')}")
        else:
            error = "That account is not on the saved sheet."
    elif what == "remove_group":
        n = group_sheet.remove_group(group)
        if n:
            log("saved_sheet_remove_group", actor=request.user, request=request, detail=f"{group}, {n} accounts")
        else:
            error = "That group is not on the saved sheet."
    elif what == "set_pct":
        ok, error = group_sheet.set_pct(group, request.POST.get("pct", ""), request.POST.get("apct"), request.POST.get("aadd"))
        if ok:
            log("saved_sheet_set_pct", actor=request.user, request=request, detail=f"{group} {request.POST.get('pct', '')} A-book {request.POST.get('apct', '(unchanged)')} added {request.POST.get('aadd', '(unchanged)')}")
    else:
        error = "Unknown change."
    return JsonResponse({"ok": not error, "error": error, **group_sheet.saved_json(group_sheet.saved_sheet())})


@settlement_required
def settlement_saved_sheet_xlsx(request):
    """The whole saved sheet (all groups) as one Excel file."""
    import os
    import tempfile
    from django.http import HttpResponse
    from . import group_sheet
    data = group_sheet.saved_sheet()
    fd, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    try:
        group_sheet.write_saved_workbook(data, path)
        body = open(path, "rb").read()
    finally:
        os.unlink(path)
    response = HttpResponse(body, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="saved-sheet-{timezone.localdate().isoformat()}.xlsx"'
    return response


@settlement_required
def settlement_group_sheet_xlsx(request):
    """The same sheet as an Excel file: same columns, same order, same names, totals as formulas."""
    import os
    import re
    import tempfile
    from django.http import HttpResponse
    from . import group_sheet
    sheet, error = _sheet_for(request, request.GET)
    if error:
        messages.error(request, error)
        return redirect("settlement")
    fd, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    try:
        group_sheet.write_workbook(sheet, path)
        data = open(path, "rb").read()
    finally:
        os.unlink(path)
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"group-sheet-{sheet['group']}-{sheet['start']}-{sheet['end']}").strip("_")
    response = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    return response


@settlement_required
def settlement_accounts(request):
    """The accounts of a group (?group=NAME) or one account (?login=N), as JSON for the entry sheet's list. Reads only."""
    from . import group_settlement
    login = safe_int(request.GET.get("login"), 0, 0)
    start, end, problem = group_settlement.parse_dates(request.GET.get("gfrom"), request.GET.get("gto"), timezone.localdate())
    if login:
        try:
            got = _account(login)
        except ManagerServiceError as exc:
            return JsonResponse({"accounts": [], "error": f"MT5 could not be read: {exc}"})
        if got.get("error"):
            return JsonResponse({"accounts": [], "error": got["error"]})
        info, state = got["info"], got["state"]
        accounts = [{"login": login, "name": info.name or "", "group": info.group, "currency": "", "demo": got["demo"],
                     "balance": round(state.balance, 2), "equity": round(state.equity, 2)}]
        try:
            period = group_settlement.with_period(accounts, start, end, problem)
        except ManagerServiceError as exc:
            period = group_settlement.with_period(accounts, start, end, f"P/L could not be read: {exc}")
        return JsonResponse({"error": "", "accounts": accounts, **period})
    try:
        got = group_settlement.group_accounts((request.GET.get("group") or "").strip())
        got.update(group_settlement.group_sharing((request.GET.get("group") or "").strip()))
        if not got["error"]:
            try:
                got.update(group_settlement.with_period(got["accounts"], start, end, problem))
            except ManagerServiceError as exc:
                got.update(group_settlement.with_period(got["accounts"], start, end, f"P/L could not be read: {exc}"))
        return JsonResponse(got)
    except ManagerServiceError as exc:
        return JsonResponse({"accounts": [], "error": f"MT5 could not be read: {exc}"})


@settlement_required
def settlement(request):
    if request.method == "POST":
        if not settings.SETTLEMENT_LIVE:
            messages.error(request, "Settlement is switched off for now: this desk is read only. Nothing was done.")
            return redirect("settlement")
        login = safe_int(request.POST.get("login"), 0, 0)
        back = redirect(f"{reverse('settlement')}?login={login}")
        # one form, one movement, for the login that was on the screen: a double click or a refresh never repeats it
        if not request.POST.get("nonce") or request.session.pop(NONCE, None) != f"{request.POST.get('nonce')}:{login}":
            messages.error(request, "That form was already sent or is out of date. Nothing was done; check the history and try again.")
            return back
        try:
            messages.success(request, settle(login, request.POST.get("way", ""), _amount(request.POST.get("amount", "")),
                                             a_pct=percent(request.POST.get("a_pct", "")), c_pct=percent(request.POST.get("c_pct", "")), reference=request.POST.get("reference", ""), note=request.POST.get("note", ""),
                                             actor=request.user, request=request))
        except (AccountRuleError, ValueError) as exc:
            messages.error(request, str(exc))
        except ManagerServiceError as exc:
            messages.error(request, f"MT5 refused it: {exc}")
        return back

    login = safe_int(request.GET.get("login"), 0, 0)
    account = None
    if login:
        try:
            account = _account(login)
        except ManagerServiceError as exc:
            account = {"error": f"MT5 could not be read: {exc}"}
    nonce = ""
    if account and not account.get("error"):
        nonce = secrets.token_urlsafe(16)
        request.session[NONCE] = f"{nonce}:{login}"
    sheet_nonce = secrets.token_urlsafe(16)
    request.session[SHEET_NONCE] = sheet_nonce
    # the group box: read only, nothing is written by it
    from . import group_settlement
    group = (request.GET.get("group") or "").strip()
    gstart, gend, gproblem = group_settlement.parse_dates(request.GET.get("gfrom"), request.GET.get("gto"), timezone.localdate())
    gbox = None
    if group:
        if gproblem:
            gbox = {"error": gproblem}
        else:
            try:
                gbox = group_settlement.group_box(group, gstart, gend)
            except ManagerServiceError as exc:
                gbox = {"error": f"MT5 could not be read: {exc}"}
    return render(request, "staff/settlement.html", {
        "login": login or "", "account": account, "nonce": nonce, "ways": [(k, v[2]) for k, v in WAYS.items()],
        "most_reference": MOST_REFERENCE, "history": _history(request.GET), "shown_limit": SHOWN,
        "group_choices": group_settlement.group_choices(), "group_sel": group, "gfrom": gstart, "gto": gend, "gbox": gbox,
        "live": settings.SETTLEMENT_LIVE, "sheet_nonce": sheet_nonce, "sheet_rows": load_draft(), "most_rows": MOST_ROWS, "ways_sheet": [(k, v[2]) for k, v in WAYS.items()]})


@settlement_required
def settlement_selected(request):
    """The groups the desk picked, side by side, as JSON (read only)."""
    from . import group_settlement, group_sheet
    start, end, problem = group_settlement.parse_dates(request.GET.get("gfrom"), request.GET.get("gto"), timezone.localdate())
    if problem:
        return JsonResponse({"error": problem})
    try:
        return JsonResponse(group_sheet.selection_json(group_sheet.selection(request.GET.getlist("groups"), start, end, request.GET.get("pct"), request.GET.get("apct"))))
    except ManagerServiceError as exc:
        return JsonResponse({"error": f"MT5 could not be read: {exc}"})


@settlement_required
def settlement_selected_xlsx(request):
    """The picked groups as an Excel file: the groups on top and their accounts below."""
    import os
    import tempfile
    from django.http import HttpResponse
    from . import group_settlement, group_sheet
    start, end, problem = group_settlement.parse_dates(request.GET.get("gfrom"), request.GET.get("gto"), timezone.localdate())
    try:
        data = {"error": problem} if problem else group_sheet.selection(request.GET.getlist("groups"), start, end, request.GET.get("pct"), request.GET.get("apct"))
    except ManagerServiceError as exc:
        data = {"error": f"MT5 could not be read: {exc}"}
    if data.get("error"):
        messages.error(request, data["error"])
        return redirect("settlement")
    fd, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    try:
        group_sheet.write_selection_workbook(data, path)
        body = open(path, "rb").read()
    finally:
        os.unlink(path)
    response = HttpResponse(body, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="selected-groups-{start}-{end}.xlsx"'
    return response
