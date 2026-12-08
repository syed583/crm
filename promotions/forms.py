"""The Owner's offer form: one offer at a time, with a picture and its conditions."""

from __future__ import annotations

from django import forms

from core.uploads import check_upload

from .models import BonusRule

WHEN = "%Y-%m-%dT%H:%M"     # the only shape a date-and-time box accepts


class OfferForm(forms.ModelForm):
    class Meta:
        model = BonusRule
        fields = ["name", "image", "description", "terms", "kind", "percent", "fixed_amount", "min_deposit", "max_bonus", "mode", "form",
                  "lots_to_release", "valid_days", "remove_on_withdrawal", "code", "countries", "product", "once_per_client", "requires_kyc",
                  "starts_at", "ends_at", "active"]
        labels = {"name": "Offer name", "image": "Picture (JPG or PNG)", "description": "One line under the name", "terms": "Conditions, one per line",
                  "kind": "Offer type", "percent": "Bonus % of the deposit", "fixed_amount": "Welcome amount (USD)", "min_deposit": "Smallest deposit (USD)",
                  "max_bonus": "Most one client can get (USD)", "mode": "How it is given", "form": "Given as", "lots_to_release": "Lots to trade per 100 USD of bonus",
                  "valid_days": "Days the credit stays", "remove_on_withdrawal": "Take the credit back if the client withdraws", "code": "Promo code",
                  "countries": "Only these countries", "product": "Only this account type", "once_per_client": "Only once per client",
                  "requires_kyc": "Only for verified clients", "starts_at": "Starts", "ends_at": "Ends", "active": "Show this offer to clients"}
        help_texts = {"max_bonus": "Empty = no limit", "code": "Empty = no code needed", "countries": "Empty = all. Example: India, UAE",
                      "product": "Empty = all", "valid_days": "0 = no end", "lots_to_release": "0 = the credit never becomes cash"}
        widgets = {"image": forms.FileInput(attrs={"accept": "image/jpeg,image/png"}),
                   "terms": forms.Textarea(attrs={"rows": 5, "placeholder": "Hold the deposit for 30 days\nNot valid with other offers"}),
                   "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format=WHEN),
                   "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format=WHEN)}

    NUMBERS = ("percent", "fixed_amount", "min_deposit", "lots_to_release", "valid_days")     # an empty box means 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.NUMBERS:
            self.fields[name].required = False

    def clean_image(self):
        picture = self.cleaned_data.get("image")
        if picture and "image" in self.files:
            picture = check_upload(picture)
            if picture.name.lower().endswith(".pdf"):
                raise forms.ValidationError("Choose a picture, not a PDF.")
        return picture

    def clean(self):
        data = super().clean()
        for field in self.NUMBERS:
            if data.get(field) is None and field not in self.errors:
                data[field] = 0
        if data.get("kind") == BonusRule.Kind.DEPOSIT and not (data.get("percent") or 0) > 0:
            self.add_error("percent", "A deposit offer needs a bonus %.")
        if data.get("kind") == BonusRule.Kind.WELCOME and not (data.get("fixed_amount") or 0) > 0:
            self.add_error("fixed_amount", "A welcome offer needs an amount.")
        for field in ("percent", "fixed_amount", "min_deposit", "max_bonus", "lots_to_release"):
            if (data.get(field) or 0) < 0:
                self.add_error(field, "This cannot be below zero.")
        if data.get("starts_at") and data.get("ends_at") and data["ends_at"] <= data["starts_at"]:
            self.add_error("ends_at", "The end must be after the start.")
        return data
