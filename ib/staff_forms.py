"""The "Add IB" popup on the staff IB list: staff create a partner in one step."""

from django import forms
from django.contrib.auth import get_user_model

from core.access import is_blocked
from core.countries import COUNTRY_CHOICES

from .models import IBPlan, IBProfile


class AddIBForm(forms.Form):
    first_name = forms.CharField(max_length=60, label="First Name", widget=forms.TextInput(attrs={"placeholder": "Enter first name"}))
    last_name = forms.CharField(max_length=60, label="Last Name", widget=forms.TextInput(attrs={"placeholder": "Enter last name"}))
    email = forms.EmailField(label="Email", widget=forms.EmailInput(attrs={"placeholder": "Enter email address"}))
    phone = forms.CharField(max_length=40, label="Phone", widget=forms.TextInput(attrs={"placeholder": "+971 ..."}))
    country = forms.ChoiceField(choices=[("", "Select country")] + list(COUNTRY_CHOICES), label="Country")
    ib_type = forms.ChoiceField(choices=[("individual", "Individual"), ("company", "Corporate")], label="IB Type", initial="individual")
    status = forms.ChoiceField(choices=[("active", "Active"), ("pending", "Waiting for approval"), ("suspended", "Suspended")], label="Status", initial="active")
    parent = forms.ModelChoiceField(queryset=IBProfile.objects.none(), required=False, label="Parent IB (optional)",
                                    empty_label="None: a top partner", help_text="A sub-IB keeps the rates its parent gave.")
    plan = forms.ModelChoiceField(queryset=IBPlan.objects.none(), required=False, label="Rebate rule", empty_label="-- choose a rebate rule --")
    notes = forms.CharField(max_length=255, required=False, label="Notes", widget=forms.Textarea(attrs={"rows": 4, "placeholder": "Add notes"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["parent"].queryset = IBProfile.objects.filter(status="active").select_related("client__user").order_by("code")
        self.fields["parent"].label_from_instance = lambda ib: f"{ib.code} - {ib.client}"
        self.fields["plan"].queryset = IBPlan.objects.filter(active=True, owner_ib__isnull=True).order_by("name")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        users = get_user_model().objects
        if users.filter(email__iexact=email).exists() or users.filter(username__iexact=email).exists():
            raise forms.ValidationError("Someone with this email already exists.")
        return email

    def clean_country(self):
        country = self.cleaned_data["country"]
        if is_blocked(country):
            raise forms.ValidationError(f"We cannot work with residents of {country}.")
        return country

    def clean(self):
        d = super().clean()
        if d.get("status") == "active" and not d.get("parent") and not d.get("plan"):
            self.add_error("plan", "Choose a rebate rule: an active top partner without one would earn nothing.")
        return d
