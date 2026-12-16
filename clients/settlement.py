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

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db.models import Sum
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


def settle(login: int, way: str, amount: Decimal, *, a_pct: Decimal | None, reference: str, note: str, actor, request=None) -> str:
    """Add (cr) or withdraw (dr) funds on one MT5 login, keep its A-book % and record who did it. Returns a sentence saying what happened."""
    if way not in WAYS:
        raise AccountRuleError("Choose whether to add or withdraw.")
    action, code, _ = WAYS[way]
    reference = " ".join(reference.split())[:MOST_REFERENCE]
    if not reference:
        raise AccountRuleError("Write the settlement reference.")
    if a_pct is None:
        raise AccountRuleError("Write the A-book % (0 when all of it is B-book).")
    text = f"Settlement {code} by #{actor.pk} {reference}"
    with only_one(f"settle-{login}"):                        # two withdrawals at once must not both pass the balance check
        done = move_money(login, action, amount, reference=text, note=note, method="internal", actor=actor, request=request,
                          comment=text[:31], record=f"settle_{way}", a_pct=a_pct)
    log("settlement", actor=actor, request=request, detail=f"{login} {code} {amount} A {a_pct}% ref {reference}"[:255])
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


@settlement_required
def settlement(request):
    if request.method == "POST":
        login = safe_int(request.POST.get("login"), 0, 0)
        back = redirect(f"{reverse('settlement')}?login={login}")
        # one form, one movement, for the login that was on the screen: a double click or a refresh never repeats it
        if not request.POST.get("nonce") or request.session.pop(NONCE, None) != f"{request.POST.get('nonce')}:{login}":
            messages.error(request, "That form was already sent or is out of date. Nothing was done; check the history and try again.")
            return back
        try:
            messages.success(request, settle(login, request.POST.get("way", ""), _amount(request.POST.get("amount", "")),
                                             a_pct=percent(request.POST.get("a_pct", "")), reference=request.POST.get("reference", ""), note=request.POST.get("note", ""),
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
        "group_choices": group_settlement.group_choices(), "group_sel": group, "gfrom": gstart, "gto": gend, "gbox": gbox})
