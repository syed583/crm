"""Clients, their KYC documents, their MT5 trading accounts, and an audit trail.

Flow (PRD 5A): register -> KYC -> live account(s) through the Manager API.
A client who has not passed KYC may open a demo account.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.db import models
from django.dispatch import receiver
from django.utils import timezone

from core.private_storage import get_private_storage
from mt5.models import MAX_LEVERAGE, GroupMapping, LeverageOption, MT5Group, ProductTier


class Client(models.Model):
    class Entity(models.TextChoices):
        INDIVIDUAL = "individual", "Individual"
        COMPANY = "company", "Company"

    class KYC(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="client")
    phone = models.CharField(max_length=40, blank=True)
    country = models.CharField(max_length=80)
    national_currency = models.CharField(max_length=3, default="USD", help_text="ISO code shown next to USD")
    date_of_birth = models.DateField(null=True, blank=True)
    language = models.CharField(max_length=40, blank=True)
    timezone = models.CharField(max_length=40, blank=True)
    preferred_channel = models.CharField(max_length=12, blank=True, choices=[("call", "Call"), ("email", "Email"), ("whatsapp", "WhatsApp")])
    consent_call = models.BooleanField(default=False, help_text="Marketing consent: calls")
    consent_email = models.BooleanField(default=False, help_text="Marketing consent: email")
    consent_whatsapp = models.BooleanField(default=False, help_text="Marketing consent: WhatsApp")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="owned_clients",
                              help_text="Account manager / sales owner")
    referred_by = models.ForeignKey("ib.IBProfile", null=True, blank=True, on_delete=models.SET_NULL, related_name="referrals",
                                    help_text="IB whose referral code this client registered with")
    kyc_status = models.CharField(max_length=16, choices=KYC.choices, default=KYC.NOT_STARTED)
    kyc_submitted_at = models.DateTimeField(null=True, blank=True)
    kyc_reviewed_at = models.DateTimeField(null=True, blank=True)
    kyc_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kyc_reject_reason = models.CharField(max_length=255, blank=True)
    biometric_consent_at = models.DateTimeField(null=True, blank=True)
    entity_type = models.CharField(max_length=10, choices=Entity.choices, default=Entity.INDIVIDUAL)
    onboarded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                     help_text="Staff member who made this application for the client")
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    imported_from_mt5 = models.BooleanField(default=False, help_text="Created by the MT5 import, not by the person signing up")
    invited_at = models.DateTimeField(null=True, blank=True, help_text="When the invitation to choose a password was sent")
    # Sumsub identity check (clients/kyc_sumsub.py). Only Sumsub's ids and answers are kept here, never documents or keys.
    sumsub_applicant_id = models.CharField(max_length=64, blank=True, db_index=True)
    sumsub_review_status = models.CharField(max_length=20, blank=True, help_text="Sumsub: init, pending, queued, onHold, completed")
    sumsub_answer = models.CharField(max_length=8, blank=True, help_text="Sumsub's result: GREEN or RED")
    sumsub_reject_type = models.CharField(max_length=8, blank=True, help_text="RETRY (client may fix it) or FINAL")
    sumsub_note = models.CharField(max_length=255, blank=True, help_text="Sumsub's reason or labels, or why sending failed")
    sumsub_checked_at = models.DateTimeField(null=True, blank=True)
    class RewardTo(models.TextChoices):
        WALLET = "wallet", "My CRM wallet"
        MT5 = "mt5", "Straight to my MT5 account"

    statement_daily = models.BooleanField(default=True)     # emailed account statements the client wants
    statement_weekly = models.BooleanField(default=True)
    statement_monthly = models.BooleanField(default=True)
    reward_to = models.CharField(max_length=6, choices=RewardTo.choices, default=RewardTo.WALLET, help_text="Where bonuses, prizes and partner earnings are paid")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.full_name or self.user.username

    @property
    def full_name(self) -> str:
        return f"{self.user.first_name} {self.user.last_name}".strip()

    @property
    def email(self) -> str:
        return self.user.email

    @property
    def kyc_approved(self) -> bool:
        return self.kyc_status == self.KYC.APPROVED

    @property
    def can_open_live(self) -> bool:
        """Any client may open a real account and deposit; only withdrawals (and moving money out) need approved KYC."""
        return True

    @property
    def can_open_demo(self) -> bool:
        return True


class KYCDocument(models.Model):
    class Type(models.TextChoices):
        PASSPORT = "passport", "Passport"
        NATIONAL_ID = "national_id", "National ID card"
        DRIVING_LICENCE = "driving_licence", "Driving licence"
        PROOF_OF_ADDRESS = "proof_of_address", "Proof of address"
        SELFIE = "selfie", "Face: looking straight"
        FACE_LEFT = "face_left", "Face: turned left"
        FACE_RIGHT = "face_right", "Face: turned right"
        FACE_UP = "face_up", "Face: looking up"
        FACE_DOWN = "face_down", "Face: looking down"
        ID_BACK = "id_back", "ID back side"
        BANK_STATEMENT = "bank_statement", "Bank statement"
        CERTIFICATE = "certificate_of_incorporation", "Certificate of incorporation"
        MEMORANDUM = "memorandum", "Memorandum and articles"
        SHAREHOLDERS = "shareholder_register", "Register of shareholders"
        RESOLUTION = "board_resolution", "Board resolution"
        COMPANY_ADDRESS = "company_address", "Company proof of address"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="documents")
    doc_type = models.CharField(max_length=32, choices=Type.choices)
    # stored under MEDIA_ROOT/kyc/<client id>/ and served only through a staff/owner-checked view
    file = models.FileField(upload_to="kyc/%Y/%m/", storage=get_private_storage)      # encrypted on disk
    original_name = models.CharField(max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    review_note = models.CharField(max_length=255, blank=True)
    expires_on = models.DateField(null=True, blank=True, help_text="Document expiry, if any")
    ocr_data = models.JSONField(null=True, blank=True, help_text="What the text scan found, to help the reviewer")
    ocr_text = models.TextField(blank=True)
    ocr_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self) -> str:
        return f"{self.get_doc_type_display()} for {self.client}"

    # The scan result holds the document number, birth date and the coded lines, so it is stored encrypted
    # (core.crypto, key CRM_FIELD_KEY): ocr_data = {"sealed": "..."} and ocr_text = the sealed text.
    def set_scan(self, data: dict, text: str) -> None:
        from core.crypto import seal
        self.ocr_data = {"sealed": seal({"data": data or {}})}
        self.ocr_text = seal({"text": text}) if text else ""

    @property
    def scan(self) -> dict:
        from core.crypto import unseal
        raw = self.ocr_data or {}
        if "sealed" not in raw:
            return raw                                       # written before encryption
        return unseal(raw["sealed"]).get("data", {})

    @property
    def scan_text(self) -> str:
        from core.crypto import unseal
        if not self.ocr_text or not self.ocr_text.startswith("gAAAA"):
            return self.ocr_text
        return unseal(self.ocr_text).get("text", "")


class TradingAccount(models.Model):
    class Kind(models.TextChoices):
        LIVE = "live", "Live"
        DEMO = "demo", "Demo"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="accounts")
    login = models.BigIntegerField(unique=True, help_text="MT5 login number")
    group = models.ForeignKey(MT5Group, on_delete=models.PROTECT, related_name="accounts")
    product = models.ForeignKey(ProductTier, null=True, blank=True, on_delete=models.SET_NULL)
    kind = models.CharField(max_length=8, choices=Kind.choices)
    leverage = models.PositiveIntegerField()
    currency = models.CharField(max_length=8, default="USD")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="Staff member who opened it, or empty when the client opened it")
    backend = models.CharField(max_length=8, default="live", help_text="live = real MT5 server, fake = local test backend")
    attached_existing = models.BooleanField(default=False, help_text="The account already existed on MT5 and was linked to the client (for example by the MT5 import). It is not a new account in the reports")
    last_balance = models.FloatField(null=True, blank=True)
    last_equity = models.FloatField(null=True, blank=True)
    last_credit = models.FloatField(null=True, blank=True)
    last_profit = models.FloatField(null=True, blank=True, help_text="Floating profit or loss of open trades at the last refresh")
    last_synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.login} ({self.get_kind_display()}, 1:{self.leverage})"

    @property
    def server_name(self) -> str:
        """The MT5 server name this account logs in to (demo accounts may have their own, see CRM_MT5_DEMO_SERVER_NAME)."""
        from .mt5info import server_name
        return server_name(self.kind)


class AuditLog(models.Model):
    """Who did what to a client or account. Password reveals and resets always land here (PRD 5A.6)."""

    at = models.DateTimeField(default=timezone.now)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit")
    account = models.ForeignKey(TradingAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit")
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=255, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-at"]

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M} {self.action}"


def log(action: str, *, actor=None, client=None, account=None, detail: str = "", request=None) -> AuditLog:
    ip = None
    if request is not None:
        ip = request.META.get("REMOTE_ADDR") or None
    return AuditLog.objects.create(actor=actor, client=client, account=account, action=action, detail=detail[:255], ip=ip)


def device_of(request) -> str:
    """A short "browser on system" from what the browser says about itself."""
    agent = request.META.get("HTTP_USER_AGENT", "") if request is not None else ""
    browser = next((n for key, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if key in agent), "")
    system = next((n for key, n in (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"), ("Mac OS", "Mac"), ("Linux", "Linux")) if key in agent), "")
    return " on ".join(x for x in (browser, system) if x)


@receiver(user_logged_in)
def _record_client_login(sender, request, user, **kwargs):
    client = getattr(user, "client", None)
    if client is not None and not user.is_staff:
        log("client_login", actor=user, client=client, request=request, detail=device_of(request))
    elif user.is_staff:
        log("staff_login", actor=user, request=request, detail=device_of(request))


@receiver(user_login_failed)
def _record_failed_login(sender, credentials, request=None, **kwargs):
    from django.contrib.auth import get_user_model
    name = (credentials.get("username") or "").strip()
    user = get_user_model().objects.filter(models.Q(username__iexact=name) | models.Q(email__iexact=name)).first() if name else None
    # what was typed is only kept when it names a real account: it may be a password typed in the wrong box
    who = user.username if user else "no such account"
    log("login_failed", client=getattr(user, "client", None) if user else None, request=request, detail=f"{who} | {device_of(request)}"[:250])


# every permission-flag value (bits 0..9) that lacks bit 2 (Enable connection)
NO_CONNECTION_FLAG_VALUES = [f for f in range(0, 1024) if not f & 2]


def openable_mappings(kind: str):
    """Group mappings a new account of this kind may be created in (set on the Group mapping page)."""
    return (GroupMapping.objects.filter(kind=kind, open_for_new_accounts=True, group__present_in_last_import=True)
            .exclude(group__permissions_flags__in=NO_CONNECTION_FLAG_VALUES)  # groups whose clients cannot connect
            .select_related("group", "product", "default_leverage")
            .order_by("product__sort_order", "group__name"))


def staff_openable_mappings(kind: str):
    """Every group staff may open an account of this kind in: any live (or demo) group on the server whose clients can connect.
    'Open for new accounts' only limits what clients open by themselves; those groups come first."""
    from django.db.models import Case, IntegerField, Value, When
    return (GroupMapping.objects.filter(kind=kind, group__present_in_last_import=True)
            .exclude(group__permissions_flags__in=NO_CONNECTION_FLAG_VALUES)
            .select_related("group", "product", "default_leverage")
            .annotate(client_open=Case(When(open_for_new_accounts=True, then=Value(0)), default=Value(1), output_field=IntegerField()))
            .order_by("client_open", "group__name"))


def active_leverages():
    return LeverageOption.objects.filter(active=True, value__lte=MAX_LEVERAGE)


class Transaction(models.Model):
    """A money movement on a trading account: requested by the client or posted by staff, executed on MT5 when approved."""

    class Type(models.TextChoices):
        DEPOSIT = "deposit", "Deposit"
        WITHDRAWAL = "withdrawal", "Withdrawal"
        CREDIT_IN = "credit_in", "Credit (add)"
        CREDIT_OUT = "credit_out", "Credit (remove)"
        BONUS = "bonus", "Bonus"
        ADJUSTMENT = "adjustment", "Correction"
        IB_COMMISSION = "ib_commission", "IB commission"
        WALLET_IN = "wallet_in", "From CRM wallet"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending approval"
        COMPLETED = "completed", "Completed"
        REJECTED = "rejected", "Rejected"
        FAILED = "failed", "Failed on MT5"

    class Method(models.TextChoices):
        BANK = "bank", "Bank transfer"
        CARD = "card", "Card"
        CRYPTO = "crypto", "Crypto"
        RAMEEPAY = "rameepay", "UPI / bank in INR (RameePay)"
        XLINK_VND = "xlink_vnd", "QR code in Vietnam (VND)"
        XLINK_IDR = "xlink_idr", "QRIS in Indonesia (IDR)"
        XLINK_MYR = "xlink_myr", "Online banking in Malaysia (MYR)"
        INTERNAL = "internal", "Internal / manual"
        OTHER = "other", "Other"

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="transactions")
    account = models.ForeignKey(TradingAccount, on_delete=models.PROTECT, related_name="transactions")
    type = models.CharField(max_length=16, choices=Type.choices)
    amount = models.DecimalField(max_digits=14, decimal_places=2, help_text="Always positive; the type gives the direction")
    currency = models.CharField(max_length=8, default="USD")
    method = models.CharField(max_length=10, choices=Method.choices, default=Method.BANK)
    reference = models.CharField(max_length=120, blank=True, help_text="Bank / payment reference")
    promo_code = models.CharField(max_length=30, blank=True, help_text="Promo code the client entered with the deposit")
    payout_sealed = models.TextField(blank=True, help_text="Encrypted bank or wallet details for a withdrawal")
    client_note = models.CharField(max_length=255, blank=True)
    staff_note = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    mt5_deal = models.BigIntegerField(null=True, blank=True, help_text="MT5 deal ticket once executed")
    mt5_error = models.CharField(max_length=255, blank=True)
    balance_after = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-requested_at"]

    def __str__(self) -> str:
        return f"{self.get_type_display()} {self.amount} {self.currency} on {self.account_id} ({self.status})"

    PAYOUT_LABELS = {"holder": "Account holder", "bank": "Bank", "number": "Account number / IBAN", "code": "SWIFT / IFSC",
                     "asset": "Coin", "network": "Network", "address": "Wallet address", "details": "Details", "unreadable": "Problem"}

    @property
    def payout_rows(self) -> list[tuple[str, str]]:
        """Where to send the money, for the finance team."""
        from core.crypto import unseal
        return [(self.PAYOUT_LABELS.get(k, k), v) for k, v in unseal(self.payout_sealed).items()]

    @property
    def payout_hint(self) -> str:
        """A shortened form safe to show back to the client."""
        from core.crypto import unseal
        data = unseal(self.payout_sealed)
        value = data.get("number") or data.get("address") or ""
        name = data.get("bank") or data.get("network") or ""
        return f"{name} ...{value[-4:]}" if value else name

    @property
    def signed_amount(self) -> float:
        amt = float(self.amount)
        return -amt if self.type in (self.Type.WITHDRAWAL, self.Type.CREDIT_OUT) else amt

    @property
    def is_money(self) -> bool:
        return self.type in (self.Type.DEPOSIT, self.Type.WITHDRAWAL)


class Wallet(models.Model):
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="wallet")
    balance = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    def __str__(self) -> str:
        return f"Wallet of {self.client}: {self.balance}"


class WalletEntry(models.Model):
    class Kind(models.TextChoices):
        BONUS = "bonus", "Bonus"
        IB = "ib", "Partner earnings"
        PRIZE = "prize", "Competition prize"
        TO_MT5 = "to_mt5", "Moved to MT5"
        FROM_MT5 = "from_mt5", "Moved from MT5"
        RETURNED = "returned", "Returned"

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="wallet_entries")
    amount = models.DecimalField(max_digits=14, decimal_places=2, help_text="Positive adds to the wallet, negative takes out")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    reference = models.CharField(max_length=60, unique=True, null=True, blank=True, help_text="Stops the same reward being paid twice")
    note = models.CharField(max_length=255, blank=True)
    transaction = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self) -> str:
        return f"{self.client}: {self.amount} {self.kind}"


class StatementLog(models.Model):
    """One statement per client and period, so it is never emailed twice."""

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="statements")
    kind = models.CharField(max_length=8)          # daily / weekly / monthly
    start = models.DateField()
    sent = models.BooleanField(default=True)       # False = nothing happened that day, so none was needed
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]
        unique_together = [("client", "kind", "start")]

    def __str__(self) -> str:
        return f"{self.kind} {self.start} {self.client}"


class ServerOperation(models.Model):
    """A balance, credit or bonus movement staff made on an MT5 login that is not a CRM client's account."""

    login = models.BigIntegerField(db_index=True)
    action = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    reference = models.CharField(max_length=120)
    note = models.CharField(max_length=255, blank=True)
    ticket = models.BigIntegerField(null=True, blank=True)
    ok = models.BooleanField(default=True)
    error = models.CharField(max_length=255, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    at = models.DateTimeField(auto_now_add=True)
    # settlements only: the A-book % typed for it (the rest is B-book), and the account's balance just before and just after
    a_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    c_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)       # the client / partner share typed for it; our B-book share is the rest after it and the A-book %
    balance_before = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    balance_after = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["-at"]

    def __str__(self) -> str:
        return f"{self.login} {self.action} {self.amount}"


class BookSheet(models.Model):
    """A saved A-book / B-book settlement sheet: the accounts, their balance tally and the split, as the figures were when it was saved."""

    start = models.DateField()
    end = models.DateField()
    rows = models.JSONField(default=list)
    reference = models.CharField(max_length=80, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-end", "-at"]

    def __str__(self) -> str:
        return f"Sheet {self.pk}: {self.start} to {self.end}"


class GatewayPayment(models.Model):
    """One payment a gateway told us about; the unique payment id stops it being credited twice."""

    payment_id = models.CharField(max_length=100, unique=True)
    transaction = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=8)
    credited = models.BooleanField(default=False)
    problem = models.CharField(max_length=255, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]

    def __str__(self) -> str:
        return self.payment_id


class Declaration(models.Model):
    """What a client declares about themselves (or the company), required before approval."""

    class Funds(models.TextChoices):
        SALARY = "salary", "Salary"
        BUSINESS = "business", "Business income"
        SAVINGS = "savings", "Savings"
        INVESTMENTS = "investments", "Investments"
        INHERITANCE = "inheritance", "Inheritance or gift"
        OTHER = "other", "Other"

    class Income(models.TextChoices):
        UNDER_25 = "under_25k", "Under USD 25,000"
        UP_TO_100 = "25k_100k", "USD 25,000 to 100,000"
        UP_TO_500 = "100k_500k", "USD 100,000 to 500,000"
        OVER_500 = "over_500k", "Over USD 500,000"

    class Experience(models.TextChoices):
        NONE = "none", "No experience"
        LOW = "under_1", "Under 1 year"
        MID = "1_3", "1 to 3 years"
        HIGH = "over_3", "Over 3 years"

    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="declaration")
    occupation = models.CharField("Occupation (or the company's business)", max_length=100)
    source_of_funds = models.CharField("Where the money you trade with comes from", max_length=12, choices=Funds.choices)
    annual_income = models.CharField("Yearly income", max_length=12, choices=Income.choices)
    experience = models.CharField("Trading experience", max_length=8, choices=Experience.choices)
    tax_country = models.CharField("Country where you pay tax", max_length=80)
    tax_number = models.CharField("Tax number (if you have one)", max_length=40, blank=True)
    pep = models.BooleanField("I am, or am closely linked to, a person holding public office", default=False)
    us_person = models.BooleanField("I am a US citizen or US tax resident", default=False)
    declared_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"Declarations of {self.client}"


class CompanyProfile(models.Model):
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="company")
    company_name = models.CharField(max_length=160)
    registration_number = models.CharField(max_length=60)
    country_of_incorporation = models.CharField(max_length=80)
    address = models.CharField("Registered address", max_length=255)
    business = models.CharField("What the company does", max_length=200)
    website = models.CharField(max_length=120, blank=True)
    # Sumsub background check on the company (clients/company_aml.py): sanctions, watchlists, adverse media, ongoing monitoring.
    # It informs our team; it never approves or rejects the client. Only Sumsub's ids and answers are kept here.
    aml_applicant_id = models.CharField(max_length=64, blank=True, db_index=True)
    aml_review_status = models.CharField(max_length=20, blank=True, help_text="Sumsub: init, pending, queued, onHold, completed")
    aml_answer = models.CharField(max_length=8, blank=True, help_text="Sumsub's screening result: GREEN (no hits) or RED (hits or rejected)")
    aml_note = models.CharField(max_length=255, blank=True, help_text="Sumsub's reason or labels, or why sending failed")
    aml_checked_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.company_name


class CompanyPerson(models.Model):
    class Role(models.TextChoices):
        OWNER = "ubo", "Beneficial owner (UBO)"
        DIRECTOR = "director", "Director"
        SIGNATORY = "signatory", "Authorised signatory"

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="company_people")
    role = models.CharField(max_length=10, choices=Role.choices)
    full_name = models.CharField(max_length=120)
    date_of_birth = models.DateField(null=True, blank=True)
    nationality = models.CharField(max_length=80, blank=True)
    ownership_pct = models.DecimalField("Ownership %", max_digits=5, decimal_places=2, null=True, blank=True)
    id_document = models.FileField("Identity document", upload_to="kyc/company/%Y/%m/", blank=True, storage=get_private_storage)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["role", "full_name"]

    def __str__(self) -> str:
        return f"{self.full_name} ({self.get_role_display()})"


class ClientFile(models.Model):
    """A document the team keeps for one client, or (no client) one that every client can see."""

    class Kind(models.TextChoices):
        AGREEMENT = "agreement", "Agreement"
        STATEMENT = "statement", "Statement"
        FORM = "form", "Form"
        POLICY = "policy", "Policy"
        OTHER = "other", "Other"

    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.CASCADE, related_name="files")
    title = models.CharField(max_length=160)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OTHER)
    file = models.FileField(upload_to="documents/%Y/%m/", storage=get_private_storage)
    original_name = models.CharField(max_length=255, blank=True)
    visible_to_client = models.BooleanField(default=False)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self) -> str:
        return self.title


class RameePayOrder(models.Model):
    """The rupee collection order made for one RameePay deposit, with the rate it was made at."""

    transaction = models.OneToOneField(Transaction, on_delete=models.PROTECT, related_name="rameepay_order")
    orderid = models.CharField(max_length=40, unique=True, help_text="The id sent to RameePay")
    usd_amount = models.DecimalField(max_digits=14, decimal_places=2)
    rate = models.DecimalField(max_digits=10, decimal_places=4, help_text="Rupees for 1 dollar, as it was when the order was made")
    inr_amount = models.DecimalField(max_digits=16, decimal_places=2)
    payment_url = models.CharField(max_length=500)
    system_id = models.CharField(max_length=60, blank=True, help_text="RameePay's own id for the order")
    status = models.CharField(max_length=10, default="PENDING")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.orderid}: {self.inr_amount} INR for {self.usd_amount} USD"


class XLinkOrder(models.Model):
    """The payment link made for one X-Link deposit, with the rate it was made at."""

    transaction = models.OneToOneField(Transaction, on_delete=models.PROTECT, related_name="xlink_order")
    currency = models.CharField(max_length=3)
    operation_number = models.CharField(max_length=40, unique=True, help_text="The id sent to X-Link")
    usd_amount = models.DecimalField(max_digits=14, decimal_places=2)
    rate = models.DecimalField(max_digits=14, decimal_places=4, help_text="Units of the currency for 1 dollar, as it was when the link was made")
    local_amount = models.DecimalField(max_digits=18, decimal_places=2)
    payment_url = models.CharField(max_length=800)
    system_id = models.CharField(max_length=60, blank=True)
    status = models.CharField(max_length=12, default="PENDING")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.operation_number}: {self.local_amount} {self.currency} for {self.usd_amount} USD"


class PartnerAccount(models.Model):
    """An MT5 account whose trading result belongs to a partner's settlement. An account is linked to one partner only."""

    partner = models.ForeignKey("ib.IBProfile", on_delete=models.CASCADE, related_name="settlement_accounts")
    login = models.BigIntegerField(unique=True)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["login"]

    def __str__(self) -> str:
        return f"{self.partner_id}: {self.login}"


class BookGroupSplit(models.Model):
    """The split of one MT5 group's B-book result, typed by the Owner on the All MT5 accounts page: client / partner %, A-book % (passed to the liquidity
    provider) and B-book % (ours). The three add up to 100. Only this page reads it: no money is moved and nothing is sent to MT5 or the trade bridge."""

    group_name = models.CharField(max_length=190, unique=True)
    c_pct = models.DecimalField(max_digits=5, decimal_places=2)
    a_pct = models.DecimalField(max_digits=5, decimal_places=2)
    b_pct = models.DecimalField(max_digits=5, decimal_places=2)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["group_name"]

    def __str__(self) -> str:
        return f"{self.group_name}: {self.c_pct}/{self.a_pct}/{self.b_pct}"


class DemoMark(models.Model):
    """An MT5 account the Owner marked as "treat as demo" in the CRM, for example a test account that sits in a real group or an LP coverage account. The
    All MT5 accounts page, its totals, tables and the balance check then leave it out of the real accounts and list it with the demo ones. Nothing is
    changed in MT5 or the trade bridge: the account keeps its group there."""

    login = models.BigIntegerField(unique=True)
    note = models.CharField(max_length=120, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["login"]

    def __str__(self) -> str:
        return f"{self.login} treated as demo"


class SavedRunError(Exception):
    """A saved settlement run was about to be changed or removed."""


class SavedRuns(models.QuerySet):
    def update(self, **kwargs):
        raise SavedRunError("A saved settlement run cannot be changed. Save a correction instead.")

    def delete(self):
        raise SavedRunError("A saved settlement run cannot be removed.")


class PartnerSettlement(models.Model):
    """One saved partner settlement run, as the figures were. It is never edited: a correction is a new run that points at it.

    Amounts are in USD, signed from the partner's side (plus = their side won). No money is moved by saving one."""

    partner = models.ForeignKey("ib.IBProfile", on_delete=models.PROTECT, related_name="settlements")
    partner_code = models.CharField(max_length=16)
    start = models.DateField()
    end = models.DateField()
    c_pct = models.DecimalField(max_digits=5, decimal_places=2)
    a_pct = models.DecimalField(max_digits=5, decimal_places=2)
    b_pct = models.DecimalField(max_digits=5, decimal_places=2)
    t_usd = models.DecimalField(max_digits=16, decimal_places=2)
    partner_usd = models.DecimalField(max_digits=16, decimal_places=2)
    a_usd = models.DecimalField(max_digits=16, decimal_places=2)
    b_usd = models.DecimalField(max_digits=16, decimal_places=2)
    check_ok = models.BooleanField()
    source = models.CharField(max_length=6, choices=[("mt5", "MT5 accounts"), ("manual", "Typed")])
    accounts = models.JSONField(default=list, blank=True)        # each account's figures, when the result came from MT5
    inr_rate = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    note = models.CharField(max_length=120, blank=True)
    corrects = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="corrected_by")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    at = models.DateTimeField(auto_now_add=True)

    objects = SavedRuns.as_manager()

    class Meta:
        ordering = ["-at", "-pk"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise SavedRunError("A saved settlement run cannot be changed. Save a correction instead.")
        kwargs["force_insert"] = True                            # so a run built with an existing number never overwrites it
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise SavedRunError("A saved settlement run cannot be removed.")

    def __str__(self) -> str:
        return f"#{self.pk} {self.partner_code} {self.start} to {self.end}"


class SheetDraft(models.Model):
    """The settlement desk's entry sheet as it is being filled (one sheet for the desk). It is kept here, not only in the browser, so it is the same after
    a reload or on another screen. Rows leave it when they are sent and worked; a row MT5 refused stays. Nothing here moves money."""

    rows = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")


class SheetSnapshot(models.Model):
    """A saved copy of the Settlement page's read-only Group sheet: the group, the dates, the our-sharing % used, and every row and total as they were
    when the desk pressed Save. It is a record only: it never settles, sends or moves anything, and the sheet's figures are always read fresh from MT5."""

    group_name = models.CharField(max_length=190)
    start = models.DateField()
    end = models.DateField()
    our_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)       # empty: no split was set and none was typed
    rows = models.JSONField(default=list)
    totals = models.JSONField(default=dict)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]


class AstroProfile(models.Model):
    """What a client typed in for the TRD Astro page (clients/astro.py): birth details they agreed to share, and the user id TRD Astro gave back. Deleted on request."""

    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="astro")
    full_name = models.CharField(max_length=120, blank=True)
    name_system = models.CharField(max_length=12, default="chaldean")
    gender = models.CharField(max_length=6, blank=True)
    birth_date = models.DateField()
    birth_time = models.TimeField(null=True, blank=True)
    time_quality = models.CharField(max_length=12, default="exact")
    place_name = models.CharField(max_length=120)
    place_country = models.CharField(max_length=2, blank=True)
    place_lat = models.FloatField()
    place_lon = models.FloatField()
    place_tz = models.CharField(max_length=60)
    consent_at = models.DateTimeField(default=timezone.now)
    terms_version = models.CharField(max_length=40, blank=True)
    remote_user_id = models.CharField(max_length=80, blank=True)
    remote_mode = models.CharField(max_length=5, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Astro profile of client {self.client_id}"
