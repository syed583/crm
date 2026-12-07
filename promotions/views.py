from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render

from clients.decorators import client_required
from clients.services import AccountRuleError
from core.decorators import money_role_required, role_required

from .models import BonusAward, BonusRule
from .services import claim

RuleFormSet = forms.modelformset_factory(BonusRule, fields=["name", "description", "kind", "percent", "fixed_amount", "min_deposit", "max_bonus", "code", "mode", "form",
                                                            "lots_to_release", "valid_days", "remove_on_withdrawal", "countries", "product", "once_per_client",
                                                            "requires_kyc", "starts_at", "ends_at", "active"],
                                         extra=1, can_delete=True,
                                         labels={"requires_kyc": "Needs approved KYC", "code": "Promo code", "kind": "Offer type", "form": "Given as",
                                                 "percent": "Bonus %", "lots_to_release": "Lots to release per 100 USD", "once_per_client": "Once per client"},
                                         widgets={"description": forms.TextInput(attrs={"size": 24}), "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
                                                  "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}), "code": forms.TextInput(attrs={"size": 8}),
                                                  "countries": forms.TextInput(attrs={"size": 12}), "name": forms.TextInput(attrs={"size": 14})})


@client_required
def offers(request):
    client = request.client
    rules = [r for r in BonusRule.objects.filter(active=True) if r.is_live]
    awards = client.bonus_awards.select_related("rule", "account")
    for a in awards:
        a.required = a.rule.required_lots(a.amount)
    return render(request, "promotions/offers.html", {"rules": rules, "awards": awards, "client": client})


@client_required
def claim_award(request, pk):
    award = get_object_or_404(BonusAward, pk=pk, client=request.client)
    if request.method == "POST":
        try:
            award = claim(award, actor=request.user, request=request)
            if award.status == BonusAward.Status.AWARDED:
                messages.success(request, f"{award.amount} {award.account.currency} added to account {award.account.login}.")
            else:
                messages.error(request, f"The bonus could not be added: {award.error}")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
    return redirect("client_offers")


@role_required("Owner")
def rules_settings(request):
    if request.method == "POST":
        fs = RuleFormSet(request.POST, queryset=BonusRule.objects.all())
        if fs.is_valid():
            fs.save()
            messages.success(request, "Offers saved.")
            return redirect("offer_rules")
    else:
        fs = RuleFormSet(queryset=BonusRule.objects.all())
    return render(request, "sales/formset.html", {"formset": fs, "title": "Offers and deposit bonuses",
                  "help_text": "Deposit offers pay a % of each approved deposit (Automatic) or wait for the client to claim. Welcome offers pay the fixed amount when KYC is approved. "
                               "Promo code: only deposits made with that code qualify. Lots to release: closed lots per 100 USD of credit before it turns into withdrawable balance (the bonus job checks MT5 deals). "
                               "Valid days: credit is removed after that time if not released. Remove on withdrawal: credit goes when the client withdraws from that account. Countries: names or ISO codes, comma separated."})


@money_role_required
def awards_list(request):
    if request.method == "POST" and request.POST.get("action") == "check":
        from .services import check_bonus_conditions
        r = check_bonus_conditions(actor=request.user)
        messages.success(request, f"Checked {r['checked']} award(s): {r['released']} released to balance, {r['removed']} removed." + (f" Error: {r['error']}" if r["error"] else ""))
        return redirect("offer_awards")
    awards = BonusAward.objects.select_related("rule", "client__user", "account", "deposit")[:300]
    for a in awards:
        a.required = a.rule.required_lots(a.amount)
    return render(request, "promotions/awards.html", {"awards": awards})


CardFormSet = forms.modelformset_factory(
    __import__("promotions.models", fromlist=["PromoCard"]).PromoCard,
    fields=["title", "text", "kind", "badge", "image_url", "button_text", "button_link", "rule", "sort_order", "active", "starts_at", "ends_at"],
    extra=1, can_delete=True,
    widgets={"text": forms.Textarea(attrs={"rows": 2, "cols": 28}), "title": forms.TextInput(attrs={"size": 18}), "badge": forms.TextInput(attrs={"size": 10}),
             "image_url": forms.TextInput(attrs={"size": 18}), "button_text": forms.TextInput(attrs={"size": 10}), "button_link": forms.TextInput(attrs={"size": 16}),
             "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}), "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"})})


@role_required("Owner")
def cards_settings(request):
    from .models import PromoCard
    if request.method == "POST":
        fs = CardFormSet(request.POST, queryset=PromoCard.objects.all())
        if fs.is_valid():
            fs.save()
            messages.success(request, "Home page boxes saved.")
            return redirect("promo_cards")
    else:
        fs = CardFormSet(queryset=PromoCard.objects.all())
    return render(request, "sales/formset.html", {"formset": fs, "title": "Client home page boxes (offers and announcements)",
                  "help_text": "These boxes appear under the buttons on every client's home page, in sort order. Link a box to a bonus rule to show its terms automatically. Button link examples: /client/money/ (deposit), /client/offers/ (claim), /client/copy-trading/, /client/pamm/, /client/competitions/."})
