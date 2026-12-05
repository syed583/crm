from decimal import Decimal
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm

from mt5.models import LeverageOption

from .models import Client, KYCDocument, TradingAccount, active_leverages, openable_mappings

User = get_user_model()

MAX_UPLOAD_MB = 10
ALLOWED_UPLOAD_TYPES = {"image/jpeg", "image/png", "application/pdf"}


class RegisterForm(UserCreationForm):
    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()
    phone = forms.CharField(max_length=40, required=False)
    country = forms.CharField(max_length=80)
    national_currency = forms.CharField(max_length=3, initial="USD", help_text="3-letter code, e.g. AED, INR, EUR")
    date_of_birth = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    language = forms.CharField(max_length=40, required=False)
    preferred_channel = forms.ChoiceField(required=False, choices=[("", "No preference"), ("call", "Call"), ("email", "Email"), ("whatsapp", "WhatsApp")])
    consent_email = forms.BooleanField(required=False, label="You may email me about offers")
    consent_whatsapp = forms.BooleanField(required=False, label="You may message me on WhatsApp")
    consent_call = forms.BooleanField(required=False, label="You may call me")

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name", "email")

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_national_currency(self):
        return self.cleaned_data["national_currency"].upper()

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data["email"]
        user.is_staff = False
        if commit:
            user.save()
            Client.objects.create(
                user=user,
                phone=self.cleaned_data.get("phone", ""),
                country=self.cleaned_data["country"],
                national_currency=self.cleaned_data["national_currency"],
                date_of_birth=self.cleaned_data.get("date_of_birth"),
                language=self.cleaned_data.get("language", ""),
                preferred_channel=self.cleaned_data.get("preferred_channel", ""),
                consent_email=self.cleaned_data.get("consent_email", False),
                consent_whatsapp=self.cleaned_data.get("consent_whatsapp", False),
                consent_call=self.cleaned_data.get("consent_call", False),
            )
        return user


class KYCUploadForm(forms.ModelForm):
    consent = forms.BooleanField(
        required=False,
        label="I consent to the processing of my identity documents and photo for verification",
    )

    class Meta:
        model = KYCDocument
        fields = ["doc_type", "file", "expires_on"]
        widgets = {"expires_on": forms.DateInput(attrs={"type": "date"})}

    def clean_file(self):
        f = self.cleaned_data["file"]
        if f.size > MAX_UPLOAD_MB * 1024 * 1024:
            raise forms.ValidationError(f"File is larger than {MAX_UPLOAD_MB} MB.")
        if getattr(f, "content_type", "") not in ALLOWED_UPLOAD_TYPES:
            raise forms.ValidationError("Upload a JPEG, PNG or PDF.")
        return f


class OpenAccountForm(forms.Form):
    mapping = forms.ModelChoiceField(queryset=None, label="Account type", empty_label=None)
    leverage = forms.ModelChoiceField(queryset=LeverageOption.objects.none(), empty_label=None)

    def __init__(self, *args, kind: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = kind
        qs = openable_mappings(kind)
        self.fields["mapping"].queryset = qs
        self.fields["mapping"].label_from_instance = (
            lambda m: f"{m.product.name if m.product else 'Account'} ({m.group.short_name})"
        )
        self.fields["leverage"].queryset = active_leverages()
        first = qs.first()
        if first and first.default_leverage_id:
            self.fields["leverage"].initial = first.default_leverage_id

    @property
    def has_choices(self) -> bool:
        return self.fields["mapping"].queryset.exists() and self.fields["leverage"].queryset.exists()


class KYCReviewForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approve", "Approve"), ("reject", "Reject")])
    reason = forms.CharField(max_length=255, required=False, help_text="Required when rejecting")

    def clean(self):
        data = super().clean()
        if data.get("decision") == "reject" and not data.get("reason"):
            self.add_error("reason", "Give the client a reason.")
        return data


class DocumentReviewForm(forms.Form):
    status = forms.ChoiceField(choices=KYCDocument.Status.choices)
    review_note = forms.CharField(max_length=255, required=False)


class ClientFilterForm(forms.Form):
    q = forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "name, email, username or MT5 login"}))
    kyc = forms.ChoiceField(required=False, choices=[("", "Any KYC status")] + list(Client.KYC.choices))


class RequestTransactionForm(forms.Form):
    account = forms.ModelChoiceField(queryset=TradingAccount.objects.none(), empty_label=None)
    type = forms.ChoiceField(choices=[("deposit", "Deposit"), ("withdrawal", "Withdrawal")])
    amount = forms.DecimalField(min_value=1, max_digits=14, decimal_places=2)
    method = forms.ChoiceField(choices=[(v, l) for v, l in __import__("clients.models", fromlist=["Transaction"]).Transaction.Method.choices if v != "internal"])
    reference = forms.CharField(max_length=120, required=False, help_text="Bank or payment reference, if you have one")
    note = forms.CharField(max_length=255, required=False, widget=forms.TextInput(attrs={"placeholder": "optional note"}))

    def __init__(self, *args, client, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = client.accounts.filter(kind="live", status="active")
        self.fields["account"].label_from_instance = lambda a: f"{a.login} ({a.product or a.group.short_name}, 1:{a.leverage})"


class StaffTransactionForm(forms.Form):
    account = forms.ModelChoiceField(queryset=TradingAccount.objects.none(), empty_label=None)
    type = forms.ChoiceField(choices=__import__("clients.models", fromlist=["Transaction"]).Transaction.Type.choices)
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=14, decimal_places=2)
    method = forms.ChoiceField(choices=__import__("clients.models", fromlist=["Transaction"]).Transaction.Method.choices, initial="internal")
    reference = forms.CharField(max_length=120, required=False)
    note = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, client, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = client.accounts.filter(status="active")
        self.fields["account"].label_from_instance = lambda a: f"{a.login} ({a.get_kind_display()}, {a.product or a.group.short_name})"


class ReviewTransactionForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approve", "Approve and execute on MT5"), ("reject", "Reject")])
    note = forms.CharField(max_length=255, required=False)
