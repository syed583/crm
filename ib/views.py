from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth import login
from django.shortcuts import get_object_or_404, redirect, render
from django.db import models
from django.urls import reverse
from django.utils import timezone

from clients.decorators import client_required
from clients.forms import RegisterForm
from clients.models import TradingAccount, log
from clients.services import AccountRuleError
from core.decorators import money_role_required, role_required
from core.lockout import too_many_signups
from core.models import Setting
from core.parsing import safe_int
from mt5.instruments import CATEGORIES

from .models import ContractSize, IBCommission, IBPlan, IBPlanRate, IBProfile, IBSpreadOption, plan_rate
from .rules import guarded, per_lot_split, plan_markup, FAMILY_SAMPLES, has_markup_columns
from .services import (retry_failed_payout, accept_invitation, assign_client, categories, invitation_for, invite_sub_ib, reissue_invitation, reverse_commission, set_custom_rebate, set_parent, subtree_over_cap,
                       max_depth, add_proofs, apply_for_ib, approve_ib, attribute_referral, pay_out, reject_ib, request_payout, run_commissions, set_spread,
                       apply_spread_to_accounts, ib_target_group, placed_message, markup_cap, create_ib_group, change_ib_markup)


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

class PlanForm(forms.ModelForm):
    """A plan row. The markup box may be left out of a form (older pages, scripts): then the plan keeps the markup it has."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["markup_per_lot"].required = False

    def clean_markup_per_lot(self):
        value = self.cleaned_data.get("markup_per_lot")
        return value if value is not None else (self.instance.markup_per_lot if self.instance.pk else Decimal("0"))


PlanFormSet = forms.modelformset_factory(IBPlan, form=PlanForm, fields=["name", "description", "per_lot", "markup_per_lot", "deposit_percent", "cpa_amount", "cpa_min_deposit",
                                                          "min_payout", "auto_payout", "active"], extra=1, can_delete=True,
                                         widgets={"description": forms.TextInput(attrs={"size": 26})},
                                         labels={"per_lot": "USD per lot", "deposit_percent": "Share of deposits %", "cpa_amount": "Per funded client (CPA), USD",
                                                 "cpa_min_deposit": "CPA minimum deposit",
                                                 "min_payout": "Minimum payout", "auto_payout": "Pay automatically"})
RateFormSet = forms.modelformset_factory(IBPlanRate, fields=["plan", "symbol_mask", "per_lot", "markup_per_lot"], extra=2, can_delete=True,
                                         widgets={"symbol_mask": forms.TextInput(attrs={"size": 10})})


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
    ctx = {"client": client, "ib": ib}
    if ib:
        since, until = _day(request.GET.get("from")), _day(request.GET.get("to"))
        ctx.update({"dash": _dashboard(ib, since, until), "since": since, "until": until,
            "link": referral_link(request, ib),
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
        return redirect("staff_ibs")
    ibs = IBProfile.objects.select_related("client__user", "plan", "payout_account").order_by("status", "-created_at")
    rows = [{"ib": ib, "referrals": ib.referrals.count(), "pending": ib.pending_total(), "paid": ib.paid_total(), "depth": ib.depth,
             "blocked": bool(ib.parent_id and ib.parent.status != IBProfile.Status.ACTIVE)} for ib in ibs]
    plans = list(IBPlan.objects.filter(active=True, owner_ib__isnull=True).order_by("name"))
    return render(request, "ib/staff_list.html", {"rows": rows, "plans": plans, "waiting": [r for r in rows if r["ib"].status == IBProfile.Status.PENDING],
                                                  "only_plan": plans[0] if len(plans) == 1 else None})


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
            elif action == "custom_rebate":
                from decimal import Decimal, InvalidOperation

                def amount(text):
                    try:
                        n = Decimal(str(text).strip()).quantize(Decimal("0.01"))
                    except (InvalidOperation, ValueError):
                        raise AccountRuleError(f"{text!r} is not an amount.")
                    return n
                base = request.POST.get("custom_base", "").strip()
                overrides = {}
                for i in range(min(safe_int(request.POST.get("ov_total"), 0, 0), 200)):
                    symbol, rate = request.POST.get(f"ov_symbol_{i}", "").strip(), request.POST.get(f"ov_rate_{i}", "").strip()
                    if symbol and rate:                    # an emptied rate removes that row
                        overrides[symbol] = amount(rate)
                set_custom_rebate(ib, base=amount(base) if base else None, overrides=overrides, actor=request.user, request=request)
                messages.success(request, f"Custom rebate saved for {ib.code}. Other partners on the same plan are not changed.")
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
        "custom_rows": [r for r in (ib.plan.rates.all() if ib.plan_id else []) if not r.symbol_mask.startswith("@")],
        "custom_own": bool(ib.plan_id and ib.plan.owner_ib_id == ib.pk), "symbol_names": list(ContractSize.objects.values_list("symbol", flat=True)[:5000]),
        "split_rows": [dict(per_lot_split(ib, FAMILY_SAMPLES[key]), family=label) for key, label in CATEGORIES if key in FAMILY_SAMPLES and ib.plan_id],
        "ib": ib, "link": referral_link(request, ib), "plans": IBPlan.objects.filter(active=True, owner_ib__isnull=True), "accounts": ib.client.accounts.filter(kind="live"),
        "children": ib.children.select_related("client__user", "plan"), "chain": list(reversed(ib.chain_up())), "available": ib.available_total(),
        "movable_to": [x for x in IBProfile.objects.filter(status="active").select_related("client__user") if x.pk != ib.pk and ib.pk not in {n.pk for n in x.chain_up()}],
        "referrals": ib.referrals.select_related("user"), "commissions": ib.commissions.select_related("source_client__user")[:200],
        "payouts": ib.payouts.all()[:50], "pending": ib.pending_total(), "paid": ib.paid_total(),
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


@role_required("Owner")
def plans_settings(request):
    rates_fs = RateFormSet(request.POST or None, queryset=IBPlanRate.objects.filter(plan__owner_ib__isnull=True).select_related("plan"), prefix="rates")
    if request.method == "POST":
        fs = PlanFormSet(request.POST, queryset=IBPlan.objects.filter(owner_ib__isnull=True), prefix="plans")
        if fs.is_valid() and rates_fs.is_valid():
            try:
                with guarded():                      # a save that puts a sub-IB above its parent, or the rebates above the markup, is refused
                    fs.save()
                    rates_fs.save()
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "IB plans saved.")
                for plan in IBPlan.objects.filter(owner_ib__isnull=True):
                    over = subtree_over_cap(plan)
                    if over:
                        messages.warning(request, f"Still not right from before this change: these sub-IBs earn more per lot than the IB above them ({', '.join(over)}). Their extra is not paid; lower their rates.")
                return redirect("ib_plans")
        else:
            messages.error(request, "Some rows could not be saved. Check the highlighted fields.")
    else:
        fs = PlanFormSet(queryset=IBPlan.objects.filter(owner_ib__isnull=True), prefix="plans")
    return render(request, "ib/plans.html", {"formset": fs, "rates": rates_fs, "title": "IB commission plans",
                  "help_text": "Per lot: USD per closed standard lot traded by referred clients (from MT5 deal history). Deposit share: % of each approved deposit. Auto payout pays into the IB's MT5 account when the commission job runs (python manage.py run_ib_commissions, or the Run button on the IB page)."})


@role_required("Owner")
def rebates(request):
    """One grid: what each plan pays per lot for each family of symbols."""
    from decimal import Decimal, InvalidOperation

    def money(value):
        try:
            number = Decimal(str(value).strip()).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            return None
        return number if number.is_finite() and 0 <= number <= 10000 else None

    families = [c for c in CATEGORIES if c[0] != "other"]
    if request.method == "POST":
        name = request.POST.get("new_name", "").strip()[:60]
        if name and not IBPlan.objects.filter(name__iexact=name).exists():
            IBPlan.objects.create(name=name, per_lot=money(request.POST.get("new_rate")) or Decimal("0"))
        bad = 0
        try:
            with guarded():                             # a rate above the parent's, or rebates above the company's markup, are refused: nothing is saved
                for plan in IBPlan.objects.filter(owner_ib__isnull=True):
                    if f"other_{plan.pk}" not in request.POST:
                        continue
                    other = money(request.POST.get(f"other_{plan.pk}") or "0")
                    if other is None:
                        bad += 1
                    else:
                        plan.per_lot = other
                        fields = ["per_lot"]
                        if f"markup_{plan.pk}" in request.POST:
                            markup = money(request.POST.get(f"markup_{plan.pk}") or "0")
                            if markup is None:
                                bad += 1
                            else:
                                plan.markup_per_lot = markup
                                fields.append("markup_per_lot")
                        plan.save(update_fields=fields)
                    for key, _ in families:
                        text = request.POST.get(f"{key}_{plan.pk}", "").strip()
                        mine = IBPlanRate.objects.filter(plan=plan, symbol_mask="@" + key)
                        if not text:
                            mine.delete()                       # empty = use "Everything else"
                        elif money(text) is None:
                            bad += 1
                        elif mine.exists():
                            mine.update(per_lot=money(text))
                        else:
                            IBPlanRate.objects.create(plan=plan, symbol_mask="@" + key, per_lot=money(text))
        except AccountRuleError as exc:
            messages.error(request, str(exc))
            return redirect("ib_rebates")
        log("settings_changed", actor=request.user, request=request, detail="IB rebate rates")
        messages.error(request, f"{bad} value(s) were not numbers and were left as they were.") if bad else messages.success(request, "Rebate rates saved.")
        return redirect("ib_rebates")
    rows = []
    for plan in IBPlan.objects.filter(active=True).prefetch_related("rates"):
        by = {r.symbol_mask: r.per_lot for r in plan.rates.all()}
        keeps = []
        for key, _ in families:                           # staff only: what the company keeps per lot once the rebate is paid (before any spread earning)
            m = plan_markup(plan, FAMILY_SAMPLES.get(key, "EURUSD")) if has_markup_columns() else 0
            keeps.append(m - plan_rate(plan, FAMILY_SAMPLES.get(key, "EURUSD")) if m else None)
        rows.append({"plan": plan, "keeps": list(zip([k for k, _ in families], keeps)), "cells": [(key, by.get("@" + key)) for key, _ in families],
                     "symbols": [r for r in plan.rates.all() if not r.symbol_mask.startswith("@")],
                     "partners": IBProfile.objects.filter(plan=plan, status="active").count()})
    return render(request, "ib/rebates.html", {"rows": rows, "families": families})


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
        rows.append({"ib": ib, "depth": depth, "pad": range(depth), "clients": ib.referrals.count(), "pending": ib.pending_total()})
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


SYMBOL_PAGE = 100


def _without_exact(plan, symbol: str) -> "Decimal":
    """What the plan pays for a symbol if no rate were set for that exact symbol (the family or the base rate)."""
    for r in sorted(plan.rates.all(), key=lambda r: (r.symbol_mask.startswith("@"), "*" in r.symbol_mask)):
        if r.symbol_mask.upper() != symbol.upper() and r.matches(symbol):
            return r.per_lot
    return plan.per_lot


def _symbol_changes(request):
    """The boxes the person changed on a symbol page: [(symbol, amount or None to remove)] and how many values were not amounts."""
    from decimal import Decimal, InvalidOperation
    changes, bad = [], 0
    for key, value in request.POST.items():
        if not key.startswith("rate|"):
            continue
        symbol, new = key[5:], value.strip()
        if new == request.POST.get("old|" + symbol, "").strip():
            continue                                    # untouched
        if new == "":
            changes.append((symbol, None))
            continue
        try:
            number = Decimal(new).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            bad += 1
            continue
        if not number.is_finite() or number < 0 or number > Decimal("10000"):
            bad += 1
            continue
        changes.append((symbol, number))
    return changes, bad


def _symbol_rows(plan, q: str, page_no: int):
    from django.core.paginator import Paginator
    symbols = ContractSize.objects.all()
    if q:
        symbols = symbols.filter(models.Q(symbol__icontains=q) | models.Q(description__icontains=q))
    page = Paginator(symbols.order_by("symbol"), SYMBOL_PAGE).get_page(page_no)
    exact = {r.symbol_mask.upper(): r.per_lot for r in plan.rates.all() if not r.symbol_mask.startswith("@") and "*" not in r.symbol_mask}
    return [{"symbol": s.symbol, "description": s.description, "contract": s.contract_size, "custom": exact.get(s.symbol.upper()),
             "inherited": _without_exact(plan, s.symbol)} for s in page], page


def _load_symbol_list(request) -> None:
    """Fill the symbol table from the broker's list that ships with the CRM. It writes only the symbol table, never a plan or a rate."""
    from io import StringIO
    from django.core.management import call_command
    out = StringIO()
    call_command("load_contract_sizes", stdout=out)
    messages.success(request, "The symbol list is loaded. " + out.getvalue().strip().splitlines()[0])


def _report_symbol_save(request, changes, bad, who: str) -> None:
    if bad:
        messages.error(request, f"{bad} value(s) were not amounts and were left as they were. {len(changes)} saved.")
    elif changes:
        log("settings_changed", actor=request.user, request=request, detail=f"IB rebate by symbol on {who}: {len(changes)} change(s)")
        messages.success(request, f"{len(changes)} symbol rebate(s) saved.")
    else:
        messages.success(request, "Nothing was changed.")


@role_required("Owner")
def rebate_symbols(request):
    """Set the rebate for single symbols on a plan, exactly as the account's group names them (XAUUSD.c and XAUUSD.cnt are two symbols)."""
    from urllib.parse import urlencode
    plans = list(IBPlan.objects.filter(active=True, owner_ib__isnull=True).order_by("name"))
    plan = next((p for p in plans if str(p.pk) == (request.GET.get("plan") or request.POST.get("plan"))), plans[0] if plans else None)
    q = (request.GET.get("q") or request.POST.get("q") or "").strip()
    page_no = safe_int(request.GET.get("page") or request.POST.get("page"), 1, 1)
    back = reverse("ib_symbol_rebates") + "?" + urlencode({"plan": plan.pk if plan else "", "q": q, "page": page_no})
    if request.method == "POST":
        if request.POST.get("action") == "load_symbols":
            _load_symbol_list(request)
            return redirect(back)
        if plan is not None:
            exact = {r.symbol_mask.upper(): r for r in plan.rates.all() if not r.symbol_mask.startswith("@") and "*" not in r.symbol_mask}
            changes, bad = _symbol_changes(request)
            try:
                with guarded():
                    for symbol, number in changes:
                        row = exact.get(symbol.upper())
                        if number is None:
                            if row is not None:
                                row.delete()
                        elif row is None:
                            IBPlanRate.objects.create(plan=plan, symbol_mask=symbol, per_lot=number)
                        else:
                            row.per_lot = number
                            row.save(update_fields=["per_lot"])
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            else:
                _report_symbol_save(request, changes, bad, plan.name)
        return redirect(back)
    rows, page = _symbol_rows(plan, q, page_no) if plan is not None else ([], None)
    return render(request, "ib/symbol_rebates.html", {"plans": plans, "plan": plan, "q": q, "rows": rows, "page": page,
                                                      "loaded": ContractSize.objects.exists()})


@money_role_required
def ib_symbols(request, pk):
    """The same page for one IB: the rebate per exact symbol for this IB only (it gets its own copy of the plan on the first save)."""
    from urllib.parse import urlencode
    ib = get_object_or_404(IBProfile.objects.select_related("client__user", "plan", "parent__plan"), pk=pk)
    q = (request.GET.get("q") or request.POST.get("q") or "").strip()
    page_no = safe_int(request.GET.get("page") or request.POST.get("page"), 1, 1)
    back = reverse("ib_symbols", args=[ib.pk]) + "?" + urlencode({"q": q, "page": page_no})
    if request.method == "POST":
        if request.POST.get("action") == "load_symbols":
            _load_symbol_list(request)
            return redirect(back)
        if ib.plan_id is None:
            messages.error(request, "This IB has no plan yet. Activate the IB with a plan first.")
            return redirect(back)
        changes, bad = _symbol_changes(request)
        wanted = {r.symbol_mask.upper(): r.per_lot for r in ib.plan.rates.all() if not r.symbol_mask.startswith("@")}
        for symbol, number in changes:
            if number is None:
                wanted.pop(symbol.upper(), None)
            else:
                wanted[symbol.upper()] = number
        try:
            if changes:
                set_custom_rebate(ib, base=None, overrides=wanted, actor=request.user, request=request)
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        else:
            _report_symbol_save(request, changes, bad, ib.code)
        return redirect(back)
    rows, page = _symbol_rows(ib.plan, q, page_no) if ib.plan_id else ([], None)
    return render(request, "ib/symbol_rebates.html", {"ib": ib, "plan": ib.plan, "q": q, "rows": rows, "page": page, "loaded": ContractSize.objects.exists()})
