from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from clients.decorators import client_required
from clients.models import log
from clients.services import AccountRuleError
from core.decorators import money_role_required, role_required
from core.parsing import safe_int
from core.uploads import remove_file, serve_upload

from .forms import OfferForm
from .models import BonusAward, BonusRule
from .services import claim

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
    """Every offer, with its picture: make a new one, edit, switch on or off, delete."""
    if request.method == "POST":
        rule = get_object_or_404(BonusRule, pk=safe_int(request.POST.get("offer"), 0))
        action = request.POST.get("action")
        if action in ("on", "off"):
            rule.active = action == "on"
            rule.save(update_fields=["active"])
            messages.success(request, f"{rule.name} is switched {action}.")
        elif action == "delete" and rule.awards.exists():
            rule.active = False
            rule.save(update_fields=["active"])
            messages.info(request, f"{rule.name} has already been given to clients, so it is kept for the records and switched off.")
        elif action == "delete":
            messages.success(request, f"{rule.name} deleted.")
            picture = rule.image.name
            rule.delete()
            if picture:
                remove_file(rule.image.storage, picture)
        log("settings_changed", actor=request.user, request=request, detail=f"offer {rule.name}: {action}")
        return redirect("offer_rules")
    return render(request, "promotions/manage.html", {"rules": BonusRule.objects.annotate(given=Count("awards")).order_by("-active", "name")})


@role_required("Owner")
def offer_edit(request, pk=None):
    offer = get_object_or_404(BonusRule, pk=pk) if pk else BonusRule()
    old_picture = offer.image.name
    form = OfferForm(request.POST or None, request.FILES or None, instance=offer)
    if request.method == "POST" and form.is_valid():
        offer = form.save(commit=False)
        if request.POST.get("remove_image") and "image" not in request.FILES:
            offer.image = ""
        offer.save()
        if old_picture and offer.image.name != old_picture:
            remove_file(offer.image.storage, old_picture)
        log("settings_changed", actor=request.user, request=request, detail=f"offer saved: {offer.name}")
        messages.success(request, f"{offer.name} saved.")
        return redirect("offer_rules")
    return render(request, "promotions/offer_form.html", {"form": form, "offer": BonusRule.objects.filter(pk=pk).first() if pk else None})


@login_required
def offer_image(request, pk):
    """An offer's picture. Clients get it only for offers they can see or already have."""
    rule = get_object_or_404(BonusRule, pk=pk)
    if not rule.image:
        raise Http404
    client = getattr(request.user, "client", None)
    if not request.user.is_staff and not (rule.is_live or (client and rule.awards.filter(client=client).exists())):
        raise Http404
    return serve_upload(rule.image, rule.image.name)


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
