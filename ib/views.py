from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.views import LoginView, PasswordChangeView, redirect_to_login
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone

from clients.decorators import client_required
from clients.forms import RegisterForm
from clients.models import TradingAccount, log
from clients.services import AccountRuleError
from core.auth_forms import LoginForm
from core.decorators import money_role_required, role_required
from core.lockout import too_many_signups
from core.parsing import safe_int
from mt5.instruments import CATEGORIES

from .models import IBCommission, IBPlan, IBPlanRate, IBProfile, IBSpreadOption
from .services import add_proofs, apply_for_ib, approve_ib, attribute_referral, pay_out, reject_ib, request_payout, run_commissions, set_spread

PlanFormSet = forms.modelformset_factory(IBPlan, fields=["name", "description", "per_lot", "deposit_percent", "cpa_amount", "cpa_min_deposit",
                                                          "level2_percent", "level3_percent", "min_payout", "auto_payout", "active"], extra=1, can_delete=True,
                                         widgets={"description": forms.TextInput(attrs={"size": 26})},
                                         labels={"per_lot": "USD per lot", "deposit_percent": "Share of deposits %", "cpa_amount": "Per funded client (CPA), USD",
                                                 "cpa_min_deposit": "CPA minimum deposit", "level2_percent": "Level 2 share %", "level3_percent": "Level 3 share %",
                                                 "min_payout": "Minimum payout", "auto_payout": "Pay automatically"})
RateFormSet = forms.modelformset_factory(IBPlanRate, fields=["plan", "symbol_mask", "per_lot"], extra=2, can_delete=True,
                                         widgets={"symbol_mask": forms.TextInput(attrs={"size": 10})})


def partner_required(view):
    """Like client_required, but a visitor who is not logged in is sent to the partner login."""
    inner = client_required(view)

    @wraps(view)
    def outer(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), reverse("partner_login"))
        return inner(request, *args, **kwargs)
    return outer


class PartnerLogin(LoginView):
    template_name = "ib/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True
    next_page = "partner_home"
    extra_context = {"partner_area": True}


class PartnerPassword(PasswordChangeView):
    template_name = "registration/password_change.html"
    success_url = reverse_lazy("partner_home")
    extra_context = {"partner_area": True}


def partner_join(request):
    """Sign up as a partner. The application with proof follows on the partner page."""
    if request.user.is_authenticated:
        return redirect("partner_home")
    ref = (request.GET.get("ref") or request.POST.get("ref") or "").strip().upper()
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and too_many_signups(request):
        messages.error(request, "Too many tries from your connection. Please wait 15 minutes.")
        return redirect("partner_join")
    if request.method == "POST" and form.is_valid():
        user = form.save()
        user.client.terms_accepted_at = timezone.now()
        user.client.save(update_fields=["terms_accepted_at"])
        log("client_registered", actor=user, client=user.client, request=request, detail="signed up as a partner; terms accepted")
        if ref:
            attribute_referral(user.client, ref)   # a sub-partner of the partner whose link it was
        login(request, user, backend="core.backends.EmailOrUsernameBackend")
        messages.success(request, "Welcome. Send your application below.")
        return redirect("partner_home")
    return render(request, "ib/join.html", {"form": form, "ref": ref, "partner_area": True})


@partner_required
def partner(request):
    client = request.client
    ib = getattr(client, "ib", None)
    if request.method == "POST" and ib is None:
        from django.db import transaction
        files = request.FILES.getlist("proof")
        broker = request.POST.get("previous_broker", "").strip()
        if not broker:
            messages.error(request, "Tell us which broker you worked with as an IB.")
        elif not files:
            messages.error(request, "Add at least one screenshot as proof of your clients or your IB account.")
        else:
            try:
                with transaction.atomic():
                    ib = apply_for_ib(client, website=request.POST.get("website", ""), notes=request.POST.get("notes", ""), previous_broker=broker,
                                      previous_clients=safe_int(request.POST.get("previous_clients"), 0, 0), request=request)
                    add_proofs(ib, files, request=request)
            except AccountRuleError as exc:
                messages.error(request, str(exc))
                ib = None
            else:
                messages.success(request, "Application received. Our team will check your proof and reply here.")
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
            set_spread(ib, option, actor=request.user, request=request)
            messages.success(request, "Spread saved. It applies to accounts your clients open from now on.")
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "request_payout":
        if ib.status != "active" or ib.pending_total() <= 0:
            messages.error(request, "Nothing to pay out yet.")
        else:
            request_payout(ib, request=request)
            messages.success(request, "Payout requested. Our team will pay your pending commission into your payout account.")
        return redirect("partner_home")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "payout_account":
        acc = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client, kind="live")
        ib.payout_account = acc
        ib.save(update_fields=["payout_account"])
        messages.success(request, f"Commissions will be paid into {acc.login}.")
        return redirect("partner_home")
    ctx = {"client": client, "ib": ib, "partner_area": True}
    if ib:
        ctx.update({
            "link": request.build_absolute_uri(f"/register/?ref={ib.code}"),
            "sub_link": request.build_absolute_uri(f"{reverse('partner_join')}?ref={ib.code}") if ib.plan and ib.plan.level2_percent > 0 else "",
            "referrals": ib.referrals.select_related("user").order_by("-created_at")[:200],
            "commissions": ib.commissions.select_related("source_client__user")[:100],
            "payouts": ib.payouts.all()[:50],
            "pending": ib.pending_total(), "paid": ib.paid_total(),
            "live_accounts": client.accounts.filter(kind="live", status="active"),
            "rates": ib.plan.rates.all() if ib.plan else [],
            "network": _network(ib),
            "spread_options": IBSpreadOption.objects.filter(active=True),
        })
    return render(request, "ib/partner.html", ctx)


def _network(ib):
    """Referred clients by level with their lots and the commission they earned this IB."""
    from django.db.models import Sum
    from clients.models import Client
    rows = []
    level1 = list(ib.referrals.select_related("user").order_by("-created_at"))
    sub_ibs = IBProfile.objects.filter(client__in=level1, status="active")
    level2 = list(Client.objects.filter(referred_by__in=sub_ibs).select_related("user", "referred_by"))
    earned = {r["source_client"]: r for r in ib.commissions.values("source_client").annotate(amount=Sum("amount"), lots=Sum("lots"))}
    for lvl, clients in ((1, level1), (2, level2)):
        for c in clients:
            e = earned.get(c.pk, {})
            rows.append({"level": lvl, "client": c, "via": c.referred_by.code if lvl == 2 and c.referred_by else "", "lots": e.get("lots") or 0,
                         "amount": e.get("amount") or 0, "accounts": c.accounts.filter(kind="live").count()})
    return rows


@money_role_required
def ib_list(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "run":
            r = run_commissions(days=safe_int(request.POST.get("days"), 2, 1), payout=request.POST.get("payout") == "on", actor=request.user)
            messages.success(request, f"Scanned {r['accounts']} account(s), {r['deals']} closed deal(s), {r['commissions']} new commission(s). "
                             + (" Payouts: " + "; ".join(f"{c}: {m}" for c, m in r["payouts"]) if r["payouts"] else "") + (f" Error: {r['error']}" if r["error"] else ""))
        return redirect("staff_ibs")
    ibs = IBProfile.objects.select_related("client__user", "plan", "payout_account").order_by("status", "-created_at")
    rows = [{"ib": ib, "referrals": ib.referrals.count(), "pending": ib.pending_total(), "paid": ib.paid_total()} for ib in ibs]
    return render(request, "ib/staff_list.html", {"rows": rows, "plans": IBPlan.objects.filter(active=True)})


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
            elif action == "payout":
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
        "ib": ib, "plans": IBPlan.objects.filter(active=True), "accounts": ib.client.accounts.filter(kind="live"),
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
            o.save(update_fields=["name", "usd_per_lot", "active"])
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
    return render(request, "ib/spreads.html", {"options": IBSpreadOption.objects.select_related("group"), "groups": groups})


@role_required("Owner")
def plans_settings(request):
    rates_fs = RateFormSet(request.POST or None, queryset=IBPlanRate.objects.select_related("plan"), prefix="rates")
    if request.method == "POST":
        fs = PlanFormSet(request.POST, queryset=IBPlan.objects.all(), prefix="plans")
        if fs.is_valid() and rates_fs.is_valid():
            fs.save()
            rates_fs.save()
            messages.success(request, "IB plans saved.")
            return redirect("ib_plans")
        messages.error(request, "Some rows could not be saved. Check the highlighted fields.")
    else:
        fs = PlanFormSet(queryset=IBPlan.objects.all(), prefix="plans")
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
        for plan in IBPlan.objects.all():
            if f"other_{plan.pk}" not in request.POST:
                continue
            other = money(request.POST.get(f"other_{plan.pk}") or "0")
            if other is None:
                bad += 1
            else:
                plan.per_lot = other
                plan.save(update_fields=["per_lot"])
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
        log("settings_changed", actor=request.user, request=request, detail="IB rebate rates")
        messages.error(request, f"{bad} value(s) were not numbers and were left as they were.") if bad else messages.success(request, "Rebate rates saved.")
        return redirect("ib_rebates")
    rows = []
    for plan in IBPlan.objects.filter(active=True).prefetch_related("rates"):
        by = {r.symbol_mask: r.per_lot for r in plan.rates.all()}
        rows.append({"plan": plan, "cells": [(key, by.get("@" + key)) for key, _ in families],
                     "symbols": [r for r in plan.rates.all() if not r.symbol_mask.startswith("@")],
                     "partners": IBProfile.objects.filter(plan=plan, status="active").count()})
    return render(request, "ib/rebates.html", {"rows": rows, "families": families})
