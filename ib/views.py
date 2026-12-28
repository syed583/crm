from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import login
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from clients.decorators import client_required
from clients.forms import RegisterForm
from django.db.models import Count

from clients.models import TradingAccount, log, openable_mappings
from clients.services import AccountRuleError
from core.decorators import money_role_required, role_required
from core.lockout import too_many_signups
from core.models import Setting
from core.parsing import safe_int
from mt5.instruments import CATEGORIES

from mt5.models import MT5Group

from .models import IBCommission, IBPlan, IBProfile, IBSpreadOption, IBTypeRate
from .overview import overview as ib_overview
from .rules import guarded
from .services import (retry_failed_payout, accept_invitation, assign_client, categories, invitation_for, invite_sub_ib, reissue_invitation, reverse_commission, set_parent,
                       max_depth, add_proofs, apply_for_ib, approve_ib, attribute_referral, pay_out, reject_ib, request_payout, run_commissions, set_spread,
                       apply_spread_to_accounts, ib_target_group, placed_message, markup_cap, create_ib_group, change_ib_markup,
                       parent_decide, my_account_types, type_rate, type_cap, set_type_rates, parse_type_rates, parse_type_rate, apply_under)


def _markups_from(post) -> dict:
    """The markup per family typed in a form (fields markup_forex, markup_gold ...)."""
    from mt5.markup import FAMILIES, MarkupError, clean
    try:
        return clean({f: post.get("markup_" + f) for f in FAMILIES})
    except MarkupError as exc:
        raise AccountRuleError(str(exc))


def _markup_rows(ib) -> list:
    """(family key, label, this IB's points, the cap from the IB above or None) for the forms and tables."""
    from mt5.instruments import CATEGORIES
    cap = markup_cap(ib.parent) if ib.parent_id else None
    return [(key, label, int((ib.markup or {}).get(key, 0) or 0), cap[key] if cap is not None else None) for key, label in CATEGORIES]


FIND_BY = (("user_id", "User ID"), ("client_id", "Client ID"), ("email", "Email"), ("login", "MT5 login"))


def _template_groups() -> list:
    """Real groups on the server that clients can log in to: what an IB's own group can be copied from."""
    from clients.models import NO_CONNECTION_FLAG_VALUES
    from mt5.models import GroupMapping
    return list(GroupMapping.objects.filter(kind="live", group__present_in_last_import=True, group__name__startswith="real")
                .exclude(group__permissions_flags__in=NO_CONNECTION_FLAG_VALUES).select_related("group").order_by("group__name"))


def find_client(find_by: str, value: str):
    """The one client a staff member means: by user ID, client ID, email or MT5 login."""
    from clients.models import Client as _Client
    value = (value or "").strip()
    if not value:
        return None
    if find_by == "email":
        return _Client.objects.filter(user__email__iexact=value).select_related("user").first()
    if not value.lstrip("#").isdigit() or len(value.lstrip("#")) > 18:
        return None
    number = int(value.lstrip("#"))
    if find_by == "user_id":
        return _Client.objects.filter(user_id=number).first()
    if find_by == "client_id":
        return _Client.objects.filter(pk=number).first()
    if find_by == "login":
        account = TradingAccount.objects.filter(login=number).select_related("client").first()
        return account.client if account else None
    return None


def spread_message(r: dict, option) -> str:
    """What the partner is told after choosing a spread."""
    if option is None:
        return "Spread saved: the broker's normal spread for accounts your clients open from now on. Accounts already open keep their group."
    parts = ["Spread saved."]
    if r["moved"]:
        parts.append(f"{len(r['moved'])} live account(s) of your clients now use it.")
    if r["waiting"]:
        parts.append(f"{len(r['waiting'])} have open trades and will move to it automatically once those trades are closed.")
    if r["failed"]:
        parts.append(f"{len(r['failed'])} could not be moved; our team will check them.")
    parts.append("New live accounts your clients open will use it too.")
    return " ".join(parts)

def _public_base(request) -> str:
    """The web address people outside use: the PUBLIC_URL setting when there is one, else the address this request came to."""
    from django.conf import settings
    return (getattr(settings, "PUBLIC_URL", "") or "").rstrip("/") or request.build_absolute_uri("/").rstrip("/")


def referral_link(request, ib) -> str:
    """The one link a partner shares: https://<public address>/r/<CODE>/. Opening it and registering links the new client to the partner."""
    return f"{_public_base(request)}/r/{ib.code}/"


def invite_link(request, token: str) -> str:
    """The link a parent IB sends to a person they invite as a sub-IB: the same public address as the partner's own link."""
    return f"{_public_base(request)}{reverse('partner_invite', args=[token])}"


def ib_link(request, ib) -> str:
    """The second link of an IB who may have sub-IBs: https://<public address>/i/<CODE>/."""
    return f"{_public_base(request)}/i/{ib.code}/"


def ib_join_redirect(request, code):
    """The IB link: open the sign-up page marked as 'join as a sub-IB of this partner'."""
    if request.user.is_authenticated:
        messages.info(request, "This link is for new people. You are logged in, so it cannot make you a sub-IB. Open it in a private window or log out first.")
        return redirect("post_login")
    return redirect(reverse("register") + "?ibref=" + (code or "").strip().upper()[:16])


def referral_redirect(request, code):
    """The short link: remember the partner for this visitor, then open the sign-up page."""
    if request.user.is_authenticated:
        # a logged-in person (often the partner testing their own link) cannot sign up again: say so instead of silently opening the home page
        messages.info(request, "This link is for new clients. You are logged in, so it cannot put you under a partner. To try it, open it in a private window or log out first.")
        return redirect("post_login")
    return redirect(reverse("register") + "?ref=" + (code or "").strip().upper())


def partner_join(request):
    """The old separate sign-up address: partners now sign up like any client."""
    ref = (request.GET.get("ref") or "").strip().upper()
    return redirect(reverse("register") + (f"?ref={ref}" if ref else ""))


def partner_login(request):
    return redirect(reverse("login") + ("?next=" + request.GET["next"] if request.GET.get("next", "").startswith("/") else ""))


def partner_password(request):
    return redirect("password_change")


def _whole_number(text, top):
    try:
        n = int(str(text or "").strip())
    except ValueError:
        return None
    return n if 0 <= n <= top else None


def _month_start(text):
    """'2021-03' (or a full date) -> first day of that month; None when empty, wrong, or in the future."""
    from datetime import date, datetime
    text = (text or "").strip()
    for fmt in ("%Y-%m", "%Y-%m-%d"):
        try:
            d = datetime.strptime(text, fmt).date().replace(day=1)
        except ValueError:
            continue
        return d if date(1990, 1, 1) <= d <= timezone.localdate() else None
    return None


def _lots(text):
    from decimal import Decimal, InvalidOperation
    try:
        n = Decimal(str(text or "").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return n if n.is_finite() and 0 <= n <= 10_000_000 else None


@client_required
def partner(request):
    client = request.client
    ib = getattr(client, "ib", None)
    if request.method == "POST" and ib is None:
        from django.db import transaction
        files = request.FILES.getlist("proof")
        broker = request.POST.get("previous_broker", "").strip()
        years = _whole_number(request.POST.get("trading_years"), 80)
        since = _month_start(request.POST.get("ib_since"))
        lots = _lots(request.POST.get("monthly_lots"))
        if not broker:
            messages.error(request, "Tell us which broker you worked with as an IB.")
        elif years is None:
            messages.error(request, "Tell us how many years you have been trading (0 to 80).")
        elif since is None:
            messages.error(request, "Tell us since which month you have worked as an IB. It cannot be in the future.")
        elif lots is None:
            messages.error(request, "Tell us how many lots your clients trade in a month (0 if you are new).")
        else:
            try:
                with transaction.atomic():
                    ib = apply_for_ib(client, website=request.POST.get("website", ""), notes=request.POST.get("notes", ""), previous_broker=broker,
                                      previous_clients=safe_int(request.POST.get("previous_clients"), 0, 0), trading_years=years, ib_since=since, monthly_lots=lots,
                                      request=request)
                    if files:                                   # the page no longer asks for files; an old form that still sends them is kept working
                        add_proofs(ib, files, request=request)
            except AccountRuleError as exc:
                messages.error(request, str(exc))
                ib = None
            else:
                messages.success(request, "Application received. Our team will check it and reply here.")
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "proof":
        if ib.status not in ("pending", "rejected"):
            messages.error(request, "Your application is already decided.")
        else:
            try:
                added = add_proofs(ib, request.FILES.getlist("proof"), request=request)
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"{added} file(s) added.") if added else messages.error(request, "Choose a file to add.")
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "spread":
        if ib.status != "active":
            messages.error(request, "Your partner account is not active yet.")
        else:
            option = IBSpreadOption.objects.filter(pk=safe_int(request.POST.get("spread"), 0), active=True).first()
            try:
                set_spread(ib, option, actor=request.user, request=request)
            except AccountRuleError as exc:                # for example a sub-IB asking for more markup than its parent has
                messages.error(request, str(exc))
            else:
                messages.success(request, spread_message(apply_spread_to_accounts(ib, actor=request.user, request=request), option))
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "request_payout":
        if ib.status != "active" or ib.available_total() <= 0:
            messages.error(request, "Nothing is available to pay out yet.")
        else:
            request_payout(ib, request=request)
            messages.success(request, "Payout requested. Our team will pay your pending commission into your payout account.")
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "invite":
        try:
            rates = {"base": request.POST.get("rate_base")}
            rates.update({"@" + key: request.POST.get("rate_" + key) for key, _ in categories()})
            inv, token = invite_sub_ib(ib, name=request.POST.get("name", ""), email=request.POST.get("email", ""), country=request.POST.get("country", ""),
                                       rates=rates, created_by=request.user, markups=_markups_from(request.POST))
            request.session["new_invite"] = {"name": inv.name, "link": invite_link(request, token)}
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "new_invite_link":
        inv = ib.invitations.filter(pk=safe_int(request.POST.get("invite"), 0), status="open").first()
        try:
            if inv is None:
                raise AccountRuleError("That invitation is not waiting any more.")
            request.session["new_invite"] = {"name": inv.name, "link": invite_link(request, reissue_invitation(inv, actor=request.user))}
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "cancel_invite":
        ib.invitations.filter(pk=safe_int(request.POST.get("invite"), 0), status="open").update(status="cancelled")
        messages.success(request, "Invitation cancelled.")
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "payout_account":
        acc = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client, kind="live")
        ib.payout_account = acc
        ib.save(update_fields=["payout_account"])
        messages.success(request, f"Commissions will be paid into {acc.login}.")
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") in ("approve_sub", "reject_sub"):
        child = IBProfile.objects.filter(pk=safe_int(request.POST.get("sub"), 0), parent=ib).first()
        try:
            if child is None:
                raise AccountRuleError("This is not one of your sub-IBs.")
            approve = request.POST.get("action") == "approve_sub"
            parent_decide(ib, child, approve=approve, reason=request.POST.get("reason", ""), actor=request.user, request=request)
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Approved. Now give them their rates on the account types below." if approve else "Turned down.")
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "give_down":
        mapping_id = safe_int(request.POST.get("mapping"), 0)
        try:
            if ib.status != "active" or mapping_id not in [m.pk for m in my_account_types(ib)]:
                raise AccountRuleError("You can only give down the account types you have.")
            subs = list(ib.children.filter(status="active"))
            for child in subs:                                  # one box per sub-IB: blank = nothing on this type
                set_type_rates(child, {mapping_id: parse_type_rate(request.POST.get(f"sub_{child.pk}"))}, actor=request.user, parent=ib, request=request)
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Saved. You keep the difference on every lot they trade.")
        return redirect("partner_home")
    ctx = {"client": client, "ib": ib}
    if ib:
        since, until = _day(request.GET.get("from")), _day(request.GET.get("to"))
        ctx.update({"dash": _dashboard(ib, since, until), "since": since, "until": until,
            "link": referral_link(request, ib), "ib_link": ib_link(request, ib) if ib.can_invite and ib.status == "active" else "",
            "sub_requests": ib.children.filter(status="pending").select_related("client__user").order_by("created_at"),
            "type_table": _type_table(ib) if ib.status == "active" else [],
            "share_text": f"Open your trading account with {Setting.get('company_name')}: {referral_link(request, ib)}",
            "new_invite": request.session.pop("new_invite", None), "invitations": ib.invitations.filter(status="open")[:30],
            "can_invite": ib.status == "active" and ib.can_invite and ib.depth < max_depth(), "depth": ib.depth, "max_depth": max_depth(),
            "children": [{"ib": d, "level": d.depth - ib.depth, "clients": d.referrals.count(), "base": d.plan.per_lot if d.plan else 0} for d in ib.descendants()],
            "cap_fields": [(key, label, ib.rate_for({"forex": "EURUSD", "gold": "XAUUSD", "silver": "XAGUSD", "indices": "US30", "energy": "USOIL", "crypto": "BTCUSD", "other": "AAPL"}.get(key, "EURUSD")))
                           for key, label in categories()],
            "referrals": ib.referrals.select_related("user").order_by("-created_at")[:200],
            "commissions": ib.commissions.select_related("source_client__user")[:100],
            "payouts": ib.payouts.all()[:50],
            "pending": ib.pending_total(), "available": ib.available_total(), "paid": ib.paid_total(),
            "live_accounts": client.accounts.filter(kind="live", status="active"),
            "rates": ib.plan.rates.all() if ib.plan else [],
            "network": _network(ib),
            "spread_options": _options_with_symbols(),
            "markup_fields": [(key, label, markup_cap(ib)[key]) for key, label in categories()],
            "own_markup": _markup_rows(ib) if ib.mt5_group_id else [],
        })
    return render(request, "ib/partner.html", ctx)


def _options_with_symbols():
    """Each spread choice with the symbols of its MT5 group. The partner picks a group, never single symbols.
    Symbols come from the copy kept for 6 hours (clients.symbols), so a slow or down MT5 server does not slow this page."""
    from clients.symbols import symbols_of
    options = list(IBSpreadOption.objects.filter(active=True).select_related("group"))
    for o in options:
        o.symbols = {"error": "", "families": [], "count": 0, **_families(symbols_of(o.group))}
    return options


def _day(text):
    from datetime import datetime
    try:
        return datetime.strptime((text or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _bars(rows):
    """[(label, count)] -> rows with a bar width in percent of the biggest one."""
    top = max([n for _, n in rows] + [1])
    return [{"label": label, "count": n, "pct": round(100 * n / top) if n else 0} for label, n in rows]


def _dashboard(ib, since, until):
    """The numbers on the partner's home page. Totals and bars cover the partner's own clients and sub-IBs only; the dates narrow them."""
    from datetime import timedelta
    from django.db.models import Q, Sum
    from clients.models import Client, Transaction
    zero = Decimal("0")
    day = lambda qs, field: qs.filter(**({f"{field}__date__gte": since} if since else {}), **({f"{field}__date__lte": until} if until else {}))
    clients = day(Client.objects.filter(referred_by=ib), "created_at")
    paid_clients = Client.objects.filter(referred_by=ib)
    com = day(ib.commissions.all(), "earned_at")
    lots = lambda qs: qs.filter(kind__in=(IBCommission.Kind.LOT, IBCommission.Kind.OVERRIDE)).aggregate(s=Sum("lots"))["s"] or zero
    reversed_lots = com.filter(kind=IBCommission.Kind.REVERSAL, reversal_of__kind__in=(IBCommission.Kind.LOT, IBCommission.Kind.OVERRIDE)).aggregate(s=Sum("lots"))["s"] or zero
    money = lambda t: day(Transaction.objects.filter(client__in=paid_clients, type=t, status=Transaction.Status.COMPLETED).exclude(method="internal"), "requested_at").aggregate(s=Sum("amount"))["s"] or zero
    subs = day(IBProfile.objects.filter(pk__in=[d.pk for d in ib.descendants()]), "created_at")
    recent = timezone.now() - timedelta(days=30)
    funded = set(Transaction.objects.filter(client__in=clients, type=Transaction.Type.DEPOSIT, status=Transaction.Status.COMPLETED).values_list("client_id", flat=True))
    trading = set(ib.commissions.filter(source_client__in=clients, kind=IBCommission.Kind.LOT, earned_at__gte=recent).values_list("source_client_id", flat=True))
    Status = IBProfile.Status
    return {
        "earned": com.aggregate(s=Sum("amount"))["s"] or zero, "lots": lots(com) - reversed_lots,
        "clients": clients.count(), "sub_partners": subs.count(), "deposits": money(Transaction.Type.DEPOSIT), "withdrawals": money(Transaction.Type.WITHDRAWAL),
        "onboarding": _bars([("Sign up", clients.count()), ("KYC", clients.filter(kyc_status="pending").count()),
                             ("Approved", clients.filter(kyc_status="approved").count()), ("Rejected", clients.filter(kyc_status="rejected").count())]),
        "stage": _bars([("Funded", len(funded)), ("Trading", len(trading & {c.pk for c in clients})), ("Dormant", len(funded - trading))]),
        "sub_bars": _bars([("Sign up", subs.count()), ("Waiting for approval", subs.filter(status=Status.PENDING).count()),
                           ("Active", subs.filter(status=Status.ACTIVE).count()), ("Rejected or suspended", subs.filter(status__in=(Status.REJECTED, Status.SUSPENDED)).count())]),
    }


def _type_table(ib):
    """For the partner page: each account type the IB has, what they earn on it, and what each direct sub-IB is given (so what the IB keeps)."""
    subs = list(ib.children.filter(status="active").select_related("client__user").order_by("code"))
    given = {(r.ib_id, r.mapping_id): r.per_lot for r in IBTypeRate.objects.filter(ib__in=subs)}
    rows = []
    for m in my_account_types(ib):
        earn = type_rate(ib, m.pk)
        cap = type_cap(ib, m.pk)
        rows.append({"mapping": m, "name": (m.product.name if m.product else m.group.name), "earn": earn, "cap": cap,
                     "subs": [{"ib": s, "given": given.get((s.pk, m.pk)), "keep": (cap - given[(s.pk, m.pk)]) if (s.pk, m.pk) in given else None} for s in subs]})
    return rows


def _network(ib):
    """Clients of this IB and of every IB below them, with what each earned this IB. Nothing outside the subtree."""
    from django.db.models import Sum
    rows = []
    earned = {r["source_client"]: r for r in ib.commissions.values("source_client").annotate(amount=Sum("amount"), lots=Sum("lots"))}
    for node in [ib] + ib.descendants():
        level = node.depth - ib.depth + 1
        for c in node.referrals.select_related("user").order_by("-created_at"):
            e = earned.get(c.pk, {})
            rows.append({"level": level, "client": c, "via": "" if node.pk == ib.pk else node.code, "lots": e.get("lots") or 0,
                         "amount": e.get("amount") or 0, "accounts": c.accounts.filter(kind="live").count()})
    return rows


def partner_invite(request, token):
    """The link a parent IB sends: a new sub-IB signs up (or logs in) and is placed under them, waiting for our approval."""
    inv = invitation_for(token)
    ctx = {"inv": inv, "token": token, "problem": "" if inv and inv.usable else "This invitation is no longer valid."}
    if ctx["problem"]:
        return render(request, "ib/invite.html", ctx)
    if request.user.is_authenticated:
        client = getattr(request.user, "client", None)
        if client is None:
            ctx["problem"] = "Staff accounts cannot become partners."
        elif IBProfile.objects.filter(client=client).exists():
            ctx["problem"] = ("You are logged in as a partner already, so this invitation cannot be accepted here. "
                              "Send the link to the person you invited, or open it in a private window to try it.")
        elif request.method == "POST":
            try:
                accept_invitation(inv, client)
                messages.success(request, "Welcome. Our team will approve your partner account.")
                return redirect("partner_home")
            except AccountRuleError as exc:
                ctx["problem"] = str(exc)
        return render(request, "ib/invite.html", ctx)
    form = RegisterForm(request.POST or None, initial={"first_name": inv.name.split(" ")[0], "email": inv.email, "country": inv.country})
    if request.method == "POST" and too_many_signups(request):
        messages.error(request, "Too many tries from your connection. Please wait 15 minutes.")
        return redirect("partner_invite", token=token)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        user.client.terms_accepted_at = timezone.now()
        user.client.save(update_fields=["terms_accepted_at"])
        log("client_registered", actor=user, client=user.client, request=request, detail="signed up from a sub-IB invitation; terms accepted")
        try:
            accept_invitation(inv, user.client)
        except AccountRuleError as exc:
            ctx["problem"] = str(exc)
            return render(request, "ib/invite.html", ctx)
        login(request, user, backend="core.backends.EmailOrUsernameBackend")
        messages.success(request, "Welcome. Our team will approve your partner account.")
        return redirect("partner_home")
    ctx["form"] = form
    return render(request, "ib/invite.html", ctx)


def _quick_ib_action(request, action: str) -> None:
    """The one-click buttons of the IB list: activate, allow invitations, suspend, turn down. Everything else stays on the IB's own page."""
    ib = IBProfile.objects.select_related("client__user", "parent").filter(pk=safe_int(request.POST.get("ib"), 0)).first()
    if ib is None:
        raise AccountRuleError("That partner was not found.")
    if action == "quick_activate":
        if ib.status == IBProfile.Status.ACTIVE:
            raise AccountRuleError(f"{ib.code} is active already.")
        plan = None
        if ib.parent_id is None:                                  # a top partner needs a plan (a sub-IB keeps the rates its parent gave)
            plan = IBPlan.objects.filter(pk=safe_int(request.POST.get("plan"), 0), active=True, owner_ib__isnull=True).first() or ib.plan
            if plan is None:
                raise AccountRuleError(f"Choose a plan for {ib.code} first: without one the partner would earn nothing.")
        approve_ib(ib, plan=plan, payout_account=None, actor=request.user, request=request)
        ib.can_invite = request.POST.get("can_invite") == "on"
        ib.save(update_fields=["can_invite"])
        messages.success(request, f"{ib.code} is active{' and may invite sub-IBs' if ib.can_invite else ''}. Their link: {referral_link(request, ib)}")
    elif action == "quick_toggle_invite":
        ib.can_invite = not ib.can_invite
        ib.save(update_fields=["can_invite"])
        log("ib_invite_right", actor=request.user, client=ib.client, request=request, detail=f"{ib.code} may invite: {ib.can_invite}")
        messages.success(request, f"{ib.code} " + ("may now invite sub-IBs." if ib.can_invite else "may no longer invite sub-IBs."))
    elif action == "quick_suspend":
        if ib.status != IBProfile.Status.ACTIVE:
            raise AccountRuleError(f"{ib.code} is not active.")
        ib.status = IBProfile.Status.SUSPENDED
        ib.save(update_fields=["status"])
        log("ib_suspended", actor=request.user, client=ib.client, request=request, detail=ib.code)
        messages.success(request, f"{ib.code} is suspended: their link stops linking new clients.")
    elif action == "quick_reject":
        reject_ib(ib, reason=request.POST.get("reason", ""), actor=request.user, request=request)
        messages.success(request, f"{ib.code} was turned down. The applicant sees your reason.")


@money_role_required
def ib_list(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action.startswith("quick_") if action else False:
            try:
                _quick_ib_action(request, action)
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            return redirect("staff_ibs")
        if action == "run":
            r = run_commissions(days=safe_int(request.POST.get("days"), 2, 1), payout=request.POST.get("payout") == "on", actor=request.user)
            messages.success(request, f"Scanned {r['accounts']} account(s), {r['deals']} closed deal(s), {r['commissions']} new commission(s). "
                             + (" Payouts: " + "; ".join(f"{c}: {m}" for c, m in r["payouts"]) if r["payouts"] else "") + (f" Error: {r['error']}" if r["error"] else ""))
        if action == "add_ib":
            from .staff_forms import AddIBForm
            form = AddIBForm(request.POST)
            if form.is_valid():
                ib = _create_ib(request, form.cleaned_data)
                messages.success(request, f"IB {ib.code} created for {ib.client.full_name}. They set their own password with Forgot password on the sign-in page.")
                return redirect("staff_ib_detail", pk=ib.pk)
            return _ib_list_page(request, add_form=form)
        return redirect("staff_ibs")
    return _ib_list_page(request)


IB_PAGE_SIZES = (15, 25, 50, 100)
IB_SORTS = {"name": ("client__user__first_name", "client__user__last_name"), "country": ("client__country",), "status": ("status",), "registered": ("created_at",),
            "code": ("code",)}


def _ib_row(ib):
    return {"ib": ib, "referrals": ib.referrals.count(), "pending": ib.pending_total(), "paid": ib.paid_total(), "depth": ib.depth,
            "blocked": bool(ib.parent_id and ib.parent.status != IBProfile.Status.ACTIVE)}


def _create_ib(request, d):
    """A person, their client record and the IB profile, made together by staff. Nothing is sent: the person sets a password themselves."""
    import secrets
    from django.contrib.auth import get_user_model
    from django.db import transaction
    from clients.models import Client
    with transaction.atomic():
        user = get_user_model().objects.create_user(username=d["email"], email=d["email"], password=secrets.token_urlsafe(32),
                                                    first_name=d["first_name"], last_name=d["last_name"])
        client = Client.objects.create(user=user, phone=d["phone"], country=d["country"], entity_type=d["ib_type"], onboarded_by=request.user)
        ib = IBProfile.objects.create(client=client, code=IBProfile.new_code(), status=IBProfile.Status.PENDING, parent=d.get("parent"),
                                      plan=None if d.get("parent") else d.get("plan"), notes=d.get("notes", ""))
        log("ib_created_by_staff", actor=request.user, client=client, request=request, detail=f"{ib.code} {d['status']}")
        if d["status"] == "active":
            approve_ib(ib, plan=ib.plan, payout_account=None, actor=request.user, request=request)
        elif d["status"] == "suspended":
            ib.status = IBProfile.Status.SUSPENDED
            ib.save(update_fields=["status"])
    return ib


def _ib_list_page(request, add_form=None):
    from django.core.paginator import Paginator
    from core.countries import DIAL_BY_COUNTRY
    from .staff_forms import AddIBForm
    from django.db.models import Q
    from core.ipcountry import code_of_country, flag
    from clients.views_staff import _managers
    from portal.auto_accounts import add_context
    from .rule_views import popup_context
    from core.models import has_role
    can_manager = has_role(request.user, "Owner", "Admin")
    base = IBProfile.objects.select_related("client__user", "client__owner", "plan", "payout_account", "parent__client__user")
    qs = base
    g = request.GET
    q = (g.get("q") or "").strip()[:80]
    if q:
        digits = "".join(ch for ch in q if ch.isdigit())
        cond = (Q(code__icontains=q) | Q(client__user__first_name__icontains=q) | Q(client__user__last_name__icontains=q)
                | Q(client__user__email__icontains=q) | Q(client__user__username__icontains=q))
        if len(digits) >= 5:
            cond |= Q(client__phone__contains=digits)
        qs = qs.filter(cond)
    if g.get("status") in IBProfile.Status.values:
        qs = qs.filter(status=g["status"])
    if g.get("level") == "top":
        qs = qs.filter(parent__isnull=True)
    elif g.get("level") == "sub":
        qs = qs.filter(parent__isnull=False)
    if g.get("rule"):
        qs = qs.filter(plan_id=safe_int(g["rule"], 0))
    if g.get("date_from") or g.get("date_to"):
        from datetime import date
        for key, lookup in (("date_from", "created_at__date__gte"), ("date_to", "created_at__date__lte")):
            try:
                qs = qs.filter(**{lookup: date.fromisoformat(g.get(key) or "")})
            except ValueError:
                pass
    sort = g.get("sort") if g.get("sort") in IB_SORTS else "registered"
    descending = g.get("dir", "desc" if sort == "registered" else "asc") == "desc"
    qs = qs.order_by(*[("-" if descending else "") + f for f in IB_SORTS[sort]], "-pk")
    if g.get("export") == "1":
        return _export_ibs(request, qs)
    per = safe_int(g.get("per"), 15)
    per = per if per in IB_PAGE_SIZES else 15
    page = Paginator(qs, per).get_page(g.get("page"))
    rows = [_ib_row(ib) for ib in page.object_list]
    for r in rows:
        ib = r["ib"]
        r["flag"] = flag(code_of_country(ib.client.country))
        r["up"] = None
        if ib.parent_id:
            root = ib.chain_up()[-1]
            r["up"] = (r["depth"] - 1, ib.parent.client.full_name or ib.parent.code, ib.parent.code,
                       (1, root.client.full_name or root.code) if root.pk not in (ib.pk, ib.parent_id) else None)
    types_of = {}
    for ib_id, type_id in IBProfile.account_types.through.objects.filter(ibprofile_id__in=[r["ib"].pk for r in rows]).values_list("ibprofile_id", "groupmapping_id"):
        types_of.setdefault(ib_id, []).append(str(type_id))
    rates_of = {}
    for ib_id, type_id, per_lot in IBTypeRate.objects.filter(ib_id__in=[r["ib"].pk for r in rows]).values_list("ib_id", "mapping_id", "per_lot"):
        rates_of.setdefault(ib_id, []).append(f"{type_id}:{per_lot}")
    for r in rows:
        r["types"] = ",".join(types_of.get(r["ib"].pk, []))
        r["trates"] = ",".join(rates_of.get(r["ib"].pk, []))
        r["parent_chain"] = " › ".join(n.client.full_name or n.code for n in reversed(r["ib"].chain_up()) if n.pk != r["ib"].pk)      # the IBs above, not the IB itself
    waiting = [_ib_row(ib) for ib in base.filter(status=IBProfile.Status.PENDING).order_by("-created_at")]
    plans = list(IBPlan.objects.filter(active=True, owner_ib__isnull=True).order_by("name"))
    nums = sorted({1, 2, page.paginator.num_pages, page.number - 1, page.number, page.number + 1} & set(range(1, page.paginator.num_pages + 1)))
    pages = []
    for n in nums:
        if pages and n - pages[-1] > 1:
            pages.append(None)
        pages.append(n)
    keep, keep_sort = g.copy(), g.copy()
    keep.pop("page", None)
    for k in ("page", "sort", "dir"):
        keep_sort.pop(k, None)
    return render(request, "ib/staff_list.html", {
        "rows": rows, "plans": plans, "waiting": waiting, "only_plan": plans[0] if len(plans) == 1 else None,
        "page": page, "pages": pages, "total": page.paginator.count, "per": per, "sizes": IB_PAGE_SIZES, "sort": sort, "descending": descending,
        "query": keep.urlencode(), "query_sort": keep_sort.urlencode(), "statuses": IBProfile.Status.choices,
        "f": {"q": q, "status": g.get("status", ""), "level": g.get("level", ""), "rule": g.get("rule", ""), "date_from": g.get("date_from", ""), "date_to": g.get("date_to", "")},
        "filtered": any(g.get(k) for k in ("q", "status", "level", "rule", "date_from", "date_to")),
        "add_form": add_form or AddIBForm(), "open_add": add_form is not None, "dials": DIAL_BY_COUNTRY,
        "all_ibs": [{"pk": i.pk, "code": i.code, "name": i.client.full_name or i.code, "rule": i.plan.name if i.plan_id else ""}
                    for i in IBProfile.objects.filter(status=IBProfile.Status.ACTIVE).select_related("client__user", "plan").order_by("code")],
        "group_choices": [(g.pk, g.name) for g in MT5Group.objects.filter(present_in_last_import=True, mapping__kind="live", ib_owner__isnull=True).order_by("name")],
        "type_choices": [(m.pk, f"{m.product.name if m.product_id else 'Account'} ({m.group.short_name})") for m in openable_mappings("live")],
        "managers": _managers() if can_manager else [], "can_manager": can_manager, **add_context(), **popup_context(),
    })


def _export_ibs(request, qs):
    """The filtered IB list as a spreadsheet file; who downloaded it goes to the audit log."""
    import csv
    from datetime import timezone as dt_tz
    from django.http import HttpResponse
    log("ibs_exported", actor=request.user, request=request, detail=f"IB list downloaded: {qs.count()} row(s)")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="ibs-{timezone.now():%Y%m%d-%H%M}.csv"'
    w = csv.writer(response)
    w.writerow(["IB code", "Name", "Email", "Phone", "Country", "Status", "Level", "Parent IB code", "Rebate rule", "Clients", "Pending", "Paid", "Registered (UTC)"])
    for ib in qs.iterator(chunk_size=300):
        w.writerow([ib.code, ib.client.full_name, ib.client.email, ib.client.phone, ib.client.country, ib.get_status_display(), ib.depth,
                    ib.parent.code if ib.parent_id else "", ib.plan.name if ib.plan_id else "", ib.referrals.count(),
                    f"{ib.pending_total():.2f}", f"{ib.paid_total():.2f}", ib.created_at.astimezone(dt_tz.utc).strftime("%Y-%m-%d %H:%M")])
    return response


@money_role_required
def ib_assign(request, pk):
    """The "Assign IB / Sales" drawer of the IB list: parent IB, rebate rule, account types and account manager of one IB."""
    from django.views.decorators.http import require_POST
    return require_POST(_ib_assign)(request, pk)


def _ib_assign(request, pk):
    from core.models import has_role
    from core.parsing import safe_next
    ib = get_object_or_404(IBProfile.objects.select_related("client__user", "plan", "parent"), pk=pk)
    back = safe_next(request, reverse("staff_ibs"))
    action = request.POST.get("action")
    try:
        if action == "save_ib":
            said = []
            parent_id = safe_int(request.POST.get("parent"), 0)
            if parent_id != (ib.parent_id or 0):
                parent = IBProfile.objects.filter(pk=parent_id).first() if parent_id else None
                if parent_id and parent is None:
                    raise AccountRuleError("Choose an IB from the list.")
                set_parent(ib, parent, actor=request.user, effective_from=_when_from(request.POST.get("effective")), request=request)
                ib.refresh_from_db()
                said.append(f"under {parent.code}" if parent else "now a top IB")
            if not ib.parent_id and request.POST.get("plan"):
                plan = IBPlan.objects.filter(pk=safe_int(request.POST.get("plan"), 0), active=True, owner_ib__isnull=True).first()
                if plan is None:
                    raise AccountRuleError("Choose a rebate rule from the list.")
                if plan.pk != ib.plan_id:
                    before = ib.plan
                    ib.plan = plan
                    with guarded():
                        ib.save(update_fields=["plan"])
                    log("ib_rule_changed", actor=request.user, client=ib.client, request=request, detail=f"{ib.code} {before or 'none'} -> {plan}")
                    said.append(f"rebate rule {plan.name}")
            if request.POST.get("types_form"):
                from django.db import transaction as _tx
                with _tx.atomic():                                     # the types and their figures are saved together or not at all
                    chosen = openable_mappings("live").filter(pk__in=[safe_int(v, 0) for v in request.POST.getlist("account_types")])
                    if set(chosen.values_list("pk", flat=True)) != set(ib.account_types.values_list("pk", flat=True)):
                        ib.account_types.set(chosen)
                        log("ib_account_types_changed", actor=request.user, client=ib.client, request=request, detail=f"{ib.code}: {chosen.count() or 'all'} type(s)")
                        said.append("account types")
                    ticked = set(chosen.values_list("pk", flat=True))
                    every = [m.pk for m in openable_mappings("live")]
                    rates = {mid: (parse_type_rate(request.POST.get(f"trate_{mid}")) if mid in ticked else None) for mid in every}
                    have = {r.mapping_id: r.per_lot for r in ib.type_rates.all()}
                    if any(have.get(mid) != value for mid, value in rates.items() if (mid in have) or value is not None):
                        set_type_rates(ib, rates, actor=request.user, parent=ib.parent if ib.parent_id else None, request=request)
                        ib.account_types.set(chosen)                   # what staff ticked stays ticked, with or without a figure
                        said.append("rates per account type")
            messages.success(request, f"{ib.code}: " + (", ".join(said) + " saved." if said else "nothing changed."))
        elif action == "set_group":
            from mt5.models import GroupMapping
            group_id = safe_int(request.POST.get("group"), 0)
            group = None
            if group_id:
                group = MT5Group.objects.filter(pk=group_id, present_in_last_import=True, mapping__kind="live").first()
                if group is None:
                    raise AccountRuleError("Choose a live MT5 group from the list.")
                other = IBProfile.objects.filter(mt5_group=group).exclude(pk=ib.pk).first()
                if other is not None:
                    raise AccountRuleError(f"{group.name} already belongs to IB {other.code}. One group serves one IB.")
            before = ib.mt5_group
            ib.mt5_group = group
            ib.save(update_fields=["mt5_group"])
            log("ib_group_linked", actor=request.user, client=ib.client, request=request, detail=f"{ib.code}: {before.name if before else 'none'} -> {group.name if group else 'none'}")
            text = f"{ib.code}: group {group.name}." if group else f"{ib.code}: group removed."
            if group and request.POST.get("move") == "on":
                from .services import place_accounts, placed_message
                text += " " + placed_message(place_accounts(ib, actor=request.user, request=request))
            elif group:
                text += " Clients added from now on go into it. Tick the box next time to move the existing ones too."
            messages.success(request, text)
        elif action == "set_manager":
            from clients.views_staff import _managers
            if not has_role(request.user, "Owner", "Admin"):
                raise AccountRuleError("Only a Super admin or an Admin can change the account manager.")
            manager = next((u for u in _managers() if str(u.pk) == request.POST.get("manager")), None)
            if request.POST.get("manager") and manager is None:
                raise AccountRuleError("Choose a team member.")
            client, before = ib.client, ib.client.owner
            client.owner = manager
            client.save(update_fields=["owner"])
            log("client_manager_changed", actor=request.user, client=client, request=request, detail=f"{before or 'nobody'} -> {manager or 'nobody'}")
            messages.success(request, f"{ib.code}: account manager " + (manager.get_full_name() or manager.username if manager else "removed") + ".")
        else:
            raise AccountRuleError("Nothing to do.")
    except AccountRuleError as exc:
        messages.error(request, str(exc))
    return redirect(back)


def _setup_guide(ib):
    """The numbered setup steps shown at the top of an IB's page: what is done, what is not, and where to do it."""
    from .models import SymbolGroup
    n_groups = SymbolGroup.objects.filter(members__isnull=False).distinct().count()
    n_rules = IBPlan.objects.filter(owner_ib__isnull=True, lines__isnull=False).distinct().count()
    types = ib.account_types.count()
    return {"groups": n_groups, "rules": n_rules, "types": types, "clients": ib.referrals.count(),
            "has_rule": bool(ib.plan_id or ib.parent_id)}


@money_role_required
def ib_detail(request, pk):
    ib = get_object_or_404(IBProfile.objects.select_related("client__user", "plan"), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "approve":
                plan = IBPlan.objects.filter(pk=safe_int(request.POST.get("plan"), 0)).first()
                acc = TradingAccount.objects.filter(pk=safe_int(request.POST.get("payout_account"), 0), client=ib.client).first()
                approve_ib(ib, plan=plan, payout_account=acc, actor=request.user, request=request)
                if request.POST.get("types_form"):
                    ib.account_types.set(openable_mappings("live").filter(pk__in=[safe_int(v, 0) for v in request.POST.getlist("account_types")]))
                messages.success(request, "IB activated.")
            elif action == "reject":
                reject_ib(ib, reason=request.POST.get("reason", ""), actor=request.user, request=request)
                messages.success(request, "Application turned down. The applicant sees your reason.")
            elif action == "suspend":
                ib.status = IBProfile.Status.SUSPENDED
                ib.save(update_fields=["status"])
                messages.success(request, "IB suspended.")
            elif action == "toggle_invite":
                ib.can_invite = not ib.can_invite
                ib.save(update_fields=["can_invite"])
                messages.success(request, "This IB " + ("may now invite sub-IBs." if ib.can_invite else "may no longer invite sub-IBs."))
            elif action == "set_parent":
                parent = IBProfile.objects.filter(pk=safe_int(request.POST.get("parent"), 0)).first()
                when = _when_from(request.POST.get("effective"))
                set_parent(ib, parent, actor=request.user, effective_from=when, request=request)
                messages.success(request, "Moved. Trades before that moment keep their old path.")
            elif action == "create_group":
                if request.POST.get("confirm") != "on":
                    raise AccountRuleError("Tick the box to confirm: this creates a group on the MT5 server.")
                template = ib.parent.mt5_group.name if ib.parent_id and ib.parent.mt5_group_id else (request.POST.get("template") or "").strip()
                group, placed = create_ib_group(ib, name=(request.POST.get("name") or "").strip(), template=template,
                                                markups=_markups_from(request.POST), actor=request.user, request=request)
                messages.success(request, f"Group {group.name} created on MT5 with the markup, for {ib.code}'s clients only. " + placed_message(placed))
            elif action == "change_markup":
                change_ib_markup(ib, _markups_from(request.POST), actor=request.user, request=request)
                messages.success(request, f"Markup on {ib.mt5_group.name} changed on MT5.")
            elif action == "add_client":
                client = find_client(request.POST.get("find_by", ""), request.POST.get("value", ""))
                if client is None:
                    raise AccountRuleError("No client found. Check the number or email and what you searched by.")
                row = assign_client(client, ib, actor=request.user, effective_from=_when_from(request.POST.get("effective")), source="staff", request=request)
                messages.success(request, f"{client} (user ID {client.user_id}, client ID {client.pk}) is now under {ib.code}. "
                                          "Trades before that moment keep their earlier IB. " + placed_message(row.placed))
            elif action == "reverse":
                c = get_object_or_404(ib.commissions, pk=safe_int(request.POST.get("commission"), 0))
                row = reverse_commission(c, reason=request.POST.get("reason", ""), actor=request.user)
                messages.success(request, "Reversed with a linked negative entry." if row else "That entry cannot be reversed again.")
            elif action == "payout":
                if ib.status != IBProfile.Status.ACTIVE:
                    raise AccountRuleError("Only an active partner can be paid.")
                p = pay_out(ib, actor=request.user, request=request)
                if p is None:
                    messages.info(request, "Nothing pending to pay.")
                elif p.ok:
                    messages.success(request, f"Paid {p.amount} into {p.account.login} (MT5 deal {p.transaction.mt5_deal})." if p.account else f"Paid {p.amount} into the partner's CRM wallet.")
                else:
                    messages.error(request, f"Payout failed: {p.error}")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return redirect("staff_ib_detail", pk=pk)
    return render(request, "ib/staff_detail.html", {
        "find_by": FIND_BY, "target_group": ib_target_group(ib), "markup_rows": _markup_rows(ib),
        "suggested_group": "real\\IB\\" + ib.code, "templates": _template_groups() if not (ib.parent_id and ib.parent.mt5_group_id) else [],
        "account_choices": openable_mappings("live"), "selected_types": set(ib.account_types.values_list("pk", flat=True)),
        "rule_lines": ib.plan.lines.select_related("group").annotate(n=Count("group__members")) if ib.plan_id else [],
        "old_count": ib.plan.rates.filter(line__isnull=True).count() if ib.plan_id else 0,
        "overview": ib_overview(ib, request.GET.get("from", ""), request.GET.get("to", "")),
        "ib": ib, "link": referral_link(request, ib), "plans": IBPlan.objects.filter(active=True, owner_ib__isnull=True), "accounts": ib.client.accounts.filter(kind="live"),
        "children": ib.children.select_related("client__user", "plan"), "chain": list(reversed(ib.chain_up())), "available": ib.available_total(),
        "movable_to": [x for x in IBProfile.objects.filter(status="active").select_related("client__user") if x.pk != ib.pk and ib.pk not in {n.pk for n in x.chain_up()}],
        "referrals": ib.referrals.select_related("user"), "commissions": ib.commissions.select_related("source_client__user")[:200],
        "payouts": ib.payouts.all()[:50], "pending": ib.pending_total(), "paid": ib.paid_total(),
        "guide": _setup_guide(ib),
        "own_accounts": ib.client.accounts.select_related("group", "product")[:50], "own_tx": ib.client.transactions.select_related("account")[:100],
        "wallet_balance": getattr(getattr(ib.client, "wallet", None), "balance", 0) if hasattr(ib.client, "wallet") else 0,
        "wallet_entries": ib.client.wallet_entries.all()[:50], "company": getattr(ib.client, "company", None) if hasattr(ib.client, "company") else None,
    })


@money_role_required
def proof_file(request, pk):
    from core.uploads import serve_upload
    from .models import IBProof
    proof = get_object_or_404(IBProof.objects.select_related("ib__client"), pk=pk)
    log("ib_proof_viewed", actor=request.user, client=proof.ib.client, request=request, detail=proof.ib.code)
    return serve_upload(proof.file, proof.original_name)


@role_required("Owner")
def spreads_settings(request):
    from decimal import Decimal, InvalidOperation
    from mt5.admin_service import manageable
    from mt5.group_admin import GroupRuleError, create_spread_group
    from mt5.manager_service import ManagerServiceError
    from mt5.models import MT5Group
    def money(v):
        try:
            return max(Decimal(str(v or "0")), Decimal("0"))
        except InvalidOperation:
            return Decimal("0")
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "update":
            o = get_object_or_404(IBSpreadOption, pk=safe_int(request.POST.get("option"), 0))
            o.name = (request.POST.get("name") or o.name)[:60]
            o.usd_per_lot = money(request.POST.get("usd_per_lot"))
            o.active = request.POST.get("active") == "on"
            try:
                with guarded():
                    o.save(update_fields=["name", "usd_per_lot", "active"])
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"{o.name} saved.")
            return redirect("ib_spreads")
        if action == "add":
            points = safe_int(request.POST.get("markup_points"), 0, 0)
            name = (request.POST.get("name") or f"+{points} points")[:60]
            try:
                if request.POST.get("how") == "new":
                    if request.POST.get("confirm") != "on":
                        raise GroupRuleError("Tick the box to confirm creating a group on the live server.")
                    group = create_spread_group(request.POST.get("new_name", ""), request.POST.get("template", ""), points, actor=request.user, request=request)
                else:
                    group = MT5Group.objects.filter(pk=safe_int(request.POST.get("group"), 0), present_in_last_import=True).first()
                    if group is None:
                        raise GroupRuleError("Choose the MT5 group that carries this spread.")
                    if IBSpreadOption.objects.filter(group=group).exists():
                        raise GroupRuleError("That group already has a spread option.")
            except (GroupRuleError, ManagerServiceError) as exc:
                messages.error(request, str(exc))
            else:
                IBSpreadOption.objects.create(name=name, markup_points=points, usd_per_lot=money(request.POST.get("usd_per_lot")), group=group)
                messages.success(request, f"Spread option {name} added for {group.name}.")
            return redirect("ib_spreads")
    groups = [g for g in MT5Group.objects.filter(present_in_last_import=True).order_by("name") if manageable(g.name) and g.name.startswith("real")]
    options = list(IBSpreadOption.objects.select_related("group"))
    for o in options:
        o.symbols = _group_symbols(o.group.name)
    return render(request, "ib/spreads.html", {"options": options, "groups": groups})


def _group_symbols(group_name: str) -> dict:
    """The symbols one MT5 group can trade, by family, for the spread options page. Never raises: a down server shows a note."""
    from mt5.manager_service import ManagerServiceError, get_manager_service
    try:
        with get_manager_service() as svc:
            names = sorted(svc.group_symbols(group_name))
    except ManagerServiceError as exc:
        return {"error": str(exc), "families": [], "count": 0}
    return _families(names)


def _families(names) -> dict:
    """Symbol names sorted into families (Forex, Gold, Indices...) for showing, never for choosing."""
    from mt5 import instruments
    labels = dict(instruments.CATEGORIES)
    names = sorted(names)
    by_family: dict[str, list[str]] = {}
    for name in names:
        by_family.setdefault(instruments.category(instruments.instrument(name)), []).append(name)
    families = [(labels[key], by_family[key]) for key, _ in instruments.CATEGORIES if key in by_family]
    return {"error": "", "families": families, "count": len(names)}


def _when_from(text):
    """A date and time typed in a form (empty means now)."""
    from datetime import datetime
    try:
        return timezone.make_aware(datetime.strptime((text or "").strip(), "%Y-%m-%dT%H:%M")) if (text or "").strip() else None
    except ValueError:
        raise AccountRuleError("Write the date and time as shown.")


@money_role_required
def ib_tree(request):
    """The whole IB network, top IBs first, each with the IBs below."""
    rows = []

    def walk(ib, depth):
        figures = [f"{t.per_lot:.2f}" for t in ib.type_rates.order_by("mapping_id")]            # the USD per lot given per account type
        rows.append({"ib": ib, "depth": depth, "pad": range(depth), "clients": ib.referrals.count(), "pending": ib.pending_total(), "type_rates": " / ".join(figures)})
        for child in ib.children.select_related("client__user", "plan").order_by("code"):
            walk(child, depth + 1)

    for top in IBProfile.objects.filter(parent__isnull=True).select_related("client__user", "plan").order_by("code"):
        walk(top, 1)
    return render(request, "ib/tree.html", {"rows": rows, "max_depth": max_depth()})


@role_required("Owner")
def ib_network_settings(request):
    from core.models import Setting
    if request.method == "POST":
        Setting.set("ib_max_depth", str(min(safe_int(request.POST.get("depth"), 5, 1), 10)))
        Setting.set("ib_hold_days", str(min(safe_int(request.POST.get("hold"), 0, 0), 90)))
        log("settings_changed", actor=request.user, request=request, detail="IB network limits")
        messages.success(request, "Saved.")
        return redirect("ib_network")
    return render(request, "ib/network_settings.html", {"depth": max_depth(), "hold": Setting.get("ib_hold_days")})


def _destination(ib) -> str:
    from clients import wallet
    if wallet.wants_wallet(ib.client):
        return "CRM wallet"
    return f"MT5 {ib.payout_account.login}" if ib.payout_account else "no payout account set"


@money_role_required
def ib_payouts(request):
    """Every payout request waiting, everything that could be paid now, and every payout made."""
    from .models import IBPayout
    if request.method == "POST":
        try:
            if request.POST.get("action") == "pay":
                ib = get_object_or_404(IBProfile, pk=safe_int(request.POST.get("ib"), 0), status="active")
                p = pay_out(ib, actor=request.user, request=request)
                if p is None:
                    messages.info(request, "Nothing is available to pay for that IB.")
                elif p.ok:
                    messages.success(request, f"Paid {p.amount} to {ib.code} ({_destination(ib)}).")
                else:
                    messages.error(request, f"The payout failed: {p.error}")
            elif request.POST.get("action") == "retry":
                payout = get_object_or_404(IBPayout, pk=safe_int(request.POST.get("payout"), 0))
                n = retry_failed_payout(payout, actor=request.user)
                messages.success(request, f"{n} earning(s) can be paid again from the list above.")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return redirect("staff_ib_payouts")
    show = request.GET.get("show") if request.GET.get("show") in ("all", "failed") else "all"
    history = IBPayout.objects.select_related("ib__client__user", "account", "created_by", "transaction")
    if show == "failed":
        history = history.filter(ok=False)
    if request.GET.get("csv") == "1":
        import csv
        from django.http import HttpResponse
        from core.parsing import spreadsheet_row
        out = HttpResponse(content_type="text/csv")
        out["Content-Disposition"] = 'attachment; filename="ib-payouts.csv"'
        w = csv.writer(out)
        w.writerow(["date", "IB", "name", "amount USD", "paid to", "result", "error", "MT5 deal", "made by"])
        for p in history:
            w.writerow(spreadsheet_row([f"{p.created_at:%Y-%m-%d %H:%M}", p.ib.code, str(p.ib.client), p.amount, f"MT5 {p.account.login}" if p.account else "CRM wallet",
                                        "paid" if p.ok else "failed", p.error, getattr(p.transaction, "mt5_deal", "") or "", str(p.created_by or "")]))
        return out
    active = list(IBProfile.objects.filter(status="active").select_related("client__user", "payout_account", "plan"))
    rows = [{"ib": ib, "available": ib.available_total(), "pending": ib.pending_total(), "to": _destination(ib), "asked": ib.payout_requested_at} for ib in active]
    waiting = sorted((r for r in rows if r["asked"]), key=lambda r: r["asked"])
    ready = sorted((r for r in rows if not r["asked"] and r["available"] > 0), key=lambda r: -r["available"])
    return render(request, "ib/payouts.html", {"waiting": waiting, "ready": ready, "history": history[:300], "show": show,
                                               "total_paid": sum(p.amount for p in history if p.ok), "failed_count": IBPayout.objects.filter(ok=False).count()})


@money_role_required
def ib_guide(request):
    """Every IB page explained in plain words, with a link to each."""
    from django.urls import reverse
    from .howto import PAGES
    links = {"staff_ib_detail": "", "partner_home": ""}
    pages = [{"title": title, "purpose": purpose, "steps": steps, "url": links.get(key, None) if key in links else reverse(key)}
             for key, title, purpose, steps in PAGES]
    return render(request, "ib/guide.html", {"pages": pages})
