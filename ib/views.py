from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render

from clients.decorators import client_required
from clients.models import TradingAccount
from clients.services import AccountRuleError
from core.decorators import money_role_required, role_required

from .models import IBCommission, IBPlan, IBProfile
from .services import apply_for_ib, approve_ib, pay_out, run_commissions

PlanFormSet = forms.modelformset_factory(IBPlan, fields=["name", "per_lot", "deposit_percent", "auto_payout", "active"], extra=1, can_delete=True)


@client_required
def partner(request):
    client = request.client
    ib = getattr(client, "ib", None)
    if request.method == "POST" and ib is None:
        ib = apply_for_ib(client, website=request.POST.get("website", ""), notes=request.POST.get("notes", ""), request=request)
        messages.success(request, "Application received. We will activate your partner link shortly.")
        return redirect("client_partner")
    if request.method == "POST" and ib is not None and request.POST.get("action") == "payout_account":
        acc = get_object_or_404(TradingAccount, pk=request.POST.get("account_id"), client=client, kind="live")
        ib.payout_account = acc
        ib.save(update_fields=["payout_account"])
        messages.success(request, f"Commissions will be paid into {acc.login}.")
        return redirect("client_partner")
    ctx = {"client": client, "ib": ib}
    if ib:
        ctx.update({
            "link": request.build_absolute_uri(f"/register/?ref={ib.code}"),
            "referrals": ib.referrals.select_related("user").order_by("-created_at")[:200],
            "commissions": ib.commissions.select_related("source_client__user")[:100],
            "payouts": ib.payouts.all()[:50],
            "pending": ib.pending_total(), "paid": ib.paid_total(),
            "live_accounts": client.accounts.filter(kind="live", status="active"),
        })
    return render(request, "ib/partner.html", ctx)


@money_role_required
def ib_list(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "run":
            r = run_commissions(days=int(request.POST.get("days") or 2), payout=request.POST.get("payout") == "on", actor=request.user)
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
                plan = IBPlan.objects.filter(pk=request.POST.get("plan")).first()
                acc = TradingAccount.objects.filter(pk=request.POST.get("payout_account"), client=ib.client).first()
                approve_ib(ib, plan=plan, payout_account=acc, actor=request.user, request=request)
                messages.success(request, "IB activated.")
            elif action == "suspend":
                ib.status = IBProfile.Status.SUSPENDED
                ib.save(update_fields=["status"])
                messages.success(request, "IB suspended.")
            elif action == "payout":
                p = pay_out(ib, actor=request.user, request=request)
                if p is None:
                    messages.info(request, "Nothing pending to pay.")
                elif p.ok:
                    messages.success(request, f"Paid {p.amount} into {p.account.login} (MT5 deal {p.transaction.mt5_deal}).")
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


@role_required("Owner")
def plans_settings(request):
    if request.method == "POST":
        fs = PlanFormSet(request.POST, queryset=IBPlan.objects.all())
        if fs.is_valid():
            fs.save()
            messages.success(request, "IB plans saved.")
            return redirect("ib_plans")
    else:
        fs = PlanFormSet(queryset=IBPlan.objects.all())
    return render(request, "sales/formset.html", {"formset": fs, "title": "IB commission plans",
                  "help_text": "Per lot: USD per closed standard lot traded by referred clients (from MT5 deal history). Deposit share: % of each approved deposit. Auto payout pays into the IB's MT5 account when the commission job runs (python manage.py run_ib_commissions, or the Run button on the IB page)."})
