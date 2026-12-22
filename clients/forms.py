from decimal import Decimal
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm

from mt5.models import LeverageOption

from .models import Client, KYCDocument, TradingAccount, active_leverages, openable_mappings, staff_openable_mappings

User = get_user_model()

MAX_UPLOAD_MB = 10
ALLOWED_UPLOAD_TYPES = {"image/jpeg", "image/png", "application/pdf"}


class RegisterForm(forms.Form):
    """Signup like a standard forex CRM: email is the login, phone with country code, country, date of birth, terms."""

    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()
    dial_code = forms.ChoiceField(choices=[], initial="+971")
    phone = forms.CharField(max_length=20, help_text="Mobile number without the country code")
    country = forms.ChoiceField(choices=[])
    date_of_birth = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput, strip=False)
    password2 = forms.CharField(label="Confirm password", widget=forms.PasswordInput, strip=False)
    language = forms.CharField(max_length=40, required=False)
    preferred_channel = forms.ChoiceField(required=False, choices=[("", "No preference"), ("call", "Call"), ("email", "Email"), ("whatsapp", "WhatsApp")])
    accept_terms = forms.BooleanField(label="I have read and accept the client agreement, risk disclosure and privacy policy")
    consent_email = forms.BooleanField(required=False, label="Send me offers and news by email")
    consent_whatsapp = forms.BooleanField(required=False, label="Contact me on WhatsApp")
    consent_call = forms.BooleanField(required=False, label="You may call me")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core.countries import COUNTRY_CHOICES, DIAL_CODES
        self.fields["country"].choices = [("", "Select your country")] + COUNTRY_CHOICES
        self.fields["dial_code"].choices = DIAL_CODES

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        if User.objects.filter(email__iexact=email).exists() or User.objects.filter(username__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists. Log in instead.")
        return email

    def clean_country(self):
        from core.access import is_blocked
        country = self.cleaned_data["country"]
        if is_blocked(country):
            raise forms.ValidationError(f"We cannot open accounts for residents of {country}.")
        return country

    def clean_phone(self):
        digits = "".join(ch for ch in self.cleaned_data["phone"] if ch.isdigit())
        if len(digits) < 6:
            raise forms.ValidationError("Enter a valid mobile number.")
        return digits

    def clean_date_of_birth(self):
        from datetime import date
        dob = self.cleaned_data["date_of_birth"]
        years = (date.today() - dob).days / 365.25
        if years < 18:
            raise forms.ValidationError("You must be at least 18 years old to open an account.")
        if years > 120:
            raise forms.ValidationError("Check the date of birth.")
        return dob

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two passwords do not match.")
        if p1:
            from django.contrib.auth.password_validation import validate_password
            try:
                validate_password(p1)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return data

    @property
    def full_phone(self) -> str:
        return f"{self.cleaned_data['dial_code']}{self.cleaned_data['phone']}"

    def save(self):
        email = self.cleaned_data["email"]
        user = User.objects.create_user(username=email, email=email, password=self.cleaned_data["password1"],
                                        first_name=self.cleaned_data["first_name"].strip(), last_name=self.cleaned_data["last_name"].strip())
        Client.objects.create(
            user=user, phone=self.full_phone, country=self.cleaned_data["country"], national_currency="USD",
            date_of_birth=self.cleaned_data["date_of_birth"], language=self.cleaned_data.get("language", ""),
            preferred_channel=self.cleaned_data.get("preferred_channel", ""),
            consent_email=self.cleaned_data.get("consent_email", False), consent_whatsapp=self.cleaned_data.get("consent_whatsapp", False),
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
        from core.uploads import check_upload
        return check_upload(self.cleaned_data["file"])


class OpenAccountForm(forms.Form):
    mapping = forms.ModelChoiceField(queryset=None, label="Account type", empty_label=None)
    leverage = forms.ModelChoiceField(queryset=LeverageOption.objects.none(), empty_label=None)

    def __init__(self, *args, kind: str, staff: bool = False, client=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = kind
        qs = staff_openable_mappings(kind) if staff else openable_mappings(kind)
        if client is not None and not staff and kind == "live":
            from ib.services import allowed_account_types          # a client who joined through an IB sees only the account types that IB was given
            allowed = allowed_account_types(client)
            if allowed:
                qs = qs.filter(pk__in=allowed)
        self.fields["mapping"].queryset = qs
        if staff:       # staff choose from every group, so they see the full MT5 group name
            self.fields["mapping"].label = "MT5 group"
            self.fields["mapping"].label_from_instance = (
                lambda m: f"{m.group.name} - {m.product.name if m.product else 'no product'}{' (open to clients)' if m.open_for_new_accounts else ''}")
        else:
            self.fields["mapping"].label_from_instance = (
                lambda m: f"{m.product.name if m.product else 'Account'} ({m.group.short_name})"
            )
        self.fields["leverage"].queryset = active_leverages()
        self.fields["leverage"].widget.attrs["data-plain"] = "1"     # a plain list, so values above the product's limit can be hidden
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
    q = forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Search name, email, phone or MT5 login"}))
    kyc = forms.ChoiceField(required=False, choices=[("", "All Status")] + list(Client.KYC.choices))
    kind = forms.ChoiceField(required=False, choices=[("", "All Types")] + list(Client.Entity.choices))
    owner = forms.ChoiceField(required=False, choices=[("", "All Sales")])
    date_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        owners = get_user_model().objects.filter(owned_clients__isnull=False).distinct().order_by("first_name", "username")
        self.fields["owner"].choices = [("", "All Sales")] + [(str(u.pk), u.get_full_name() or u.username) for u in owners]


def _looks_like_card(value: str) -> bool:
    digits = value.replace(" ", "").replace("-", "")
    if not (digits.isdigit() and 13 <= len(digits) <= 19):
        return False
    total = sum(sum(divmod(int(d) * (2 if i % 2 else 1), 10)) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


class RequestTransactionForm(forms.Form):
    account = forms.ModelChoiceField(queryset=TradingAccount.objects.none(), empty_label=None)
    type = forms.ChoiceField(choices=[("deposit", "Deposit"), ("withdrawal", "Withdrawal")])
    amount = forms.DecimalField(min_value=1, max_digits=14, decimal_places=2)
    method = forms.ChoiceField(choices=[(v, l) for v, l in __import__("clients.models", fromlist=["Transaction"]).Transaction.Method.choices if v != "internal"])
    reference = forms.CharField(max_length=120, required=False, help_text="Bank or payment reference, if you have one")
    note = forms.CharField(max_length=255, required=False, widget=forms.TextInput(attrs={"placeholder": "optional note"}))
    promo_code = forms.CharField(max_length=30, required=False)
    # where a withdrawal is paid; card numbers are never collected
    holder = forms.CharField(max_length=120, required=False, label="Account holder name")
    bank = forms.CharField(max_length=120, required=False, label="Bank name")
    number = forms.CharField(max_length=60, required=False, label="Account number or IBAN")
    code = forms.CharField(max_length=20, required=False, label="SWIFT or IFSC code")
    asset = forms.CharField(max_length=20, required=False, label="Coin, e.g. USDT")
    network = forms.CharField(max_length=30, required=False, label="Network, e.g. TRC20")
    address = forms.CharField(max_length=120, required=False, label="Wallet address")
    details = forms.CharField(max_length=200, required=False, label="How should we pay you?")
    # what X-Link asks for when paying in (only some currencies need them)
    pay_bank_code = forms.CharField(max_length=40, required=False, label="Bank code, for example ACB")
    pay_account_number = forms.CharField(max_length=60, required=False, label="Your bank account number")
    pay_account_name = forms.CharField(max_length=120, required=False, label="Account holder name")
    pay_email = forms.EmailField(required=False, label="Your email")
    pay_phone = forms.CharField(max_length=30, required=False, label="Your phone number")

    PAYOUT_FIELDS = {"bank": (("holder", "bank", "number"), ("code",)), "crypto": (("asset", "network", "address"), ()),
                     "card": ((), ()), "other": (("details",), ())}

    PAYIN_NEEDS = {"xlink_vnd": ("pay_bank_code", "pay_account_number", "pay_account_name"),
                   "xlink_idr": ("pay_bank_code", "pay_email", "pay_account_name", "pay_phone"), "xlink_myr": ()}

    def clean_method(self):
        from core import gateways
        method = self.cleaned_data["method"]
        if method in gateways.METHODS and method not in gateways.available_methods():
            raise forms.ValidationError("This payment method is not available.")
        return method

    def clean(self):
        data = super().clean()
        data["payout"] = {}
        if data.get("method") in self.PAYIN_NEEDS:
            if data.get("type") == "withdrawal":
                self.add_error("method", "This payment method is for deposits only.")
                return data
            for name in self.PAYIN_NEEDS[data["method"]]:
                if not (data.get(name) or "").strip():
                    self.add_error(name, "Needed to open the payment page.")
            data["payin"] = {n: (data.get(n) or "").strip() for n in ("pay_bank_code", "pay_account_number", "pay_account_name", "pay_email", "pay_phone")}
        if data.get("type") != "withdrawal":
            return data
        if data.get("method") == "rameepay":
            self.add_error("method", "UPI / bank in INR is for deposits only.")
            return data
        required, optional = self.PAYOUT_FIELDS.get(data.get("method"), ((), ()))
        for name in required:
            if not (data.get(name) or "").strip():
                self.add_error(name, "Needed to send your withdrawal.")
        for name in (*required, *optional):
            value = (data.get(name) or "").strip()
            if name != "number" and _looks_like_card(value):
                self.add_error(name, "Please do not type a card number here.")
            elif value:
                data["payout"][name] = value
        return data

    def __init__(self, *args, client, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = client.accounts.filter(kind="live", status="active")
        self.fields["account"].label_from_instance = lambda a: f"{a.login} ({a.product or a.group.short_name}, 1:{a.leverage})"


class StaffTransactionForm(forms.Form):
    account = forms.ModelChoiceField(queryset=TradingAccount.objects.none(), empty_label=None)
    type = forms.ChoiceField(choices=[c for c in __import__("clients.models", fromlist=["Transaction"]).Transaction.Type.choices if c[0] != "wallet_in"])
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=14, decimal_places=2)
    method = forms.ChoiceField(choices=[c for c in __import__("clients.models", fromlist=["Transaction"]).Transaction.Method.choices if c[0] not in ("rameepay", "xlink_vnd", "xlink_idr", "xlink_myr")], initial="bank",
                               help_text="Internal / manual is for corrections and transfers: it triggers no offers or IB commission")
    reference = forms.CharField(max_length=120, required=False)
    note = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, client, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = client.accounts.filter(status="active")
        self.fields["account"].label_from_instance = lambda a: f"{a.login} ({a.get_kind_display()}, {a.product or a.group.short_name})"

    def clean(self):
        data = super().clean()
        if data.get("type") in ("credit_in", "credit_out", "bonus") and not (data.get("reference") or "").strip():
            self.add_error("reference", "Credit and bonus need a reference.")
        return data


class ReviewTransactionForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approve", "Approve and execute on MT5"), ("reject", "Reject")])
    note = forms.CharField(max_length=255, required=False)
