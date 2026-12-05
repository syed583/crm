"""Clients, their KYC documents, their MT5 trading accounts, and an audit trail.

Flow (PRD 5A): register -> KYC -> live account(s) through the Manager API.
A client who has not passed KYC may open a demo account.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from mt5.models import GroupMapping, LeverageOption, MT5Group, ProductTier


class Client(models.Model):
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
    kyc_status = models.CharField(max_length=16, choices=KYC.choices, default=KYC.NOT_STARTED)
    kyc_submitted_at = models.DateTimeField(null=True, blank=True)
    kyc_reviewed_at = models.DateTimeField(null=True, blank=True)
    kyc_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kyc_reject_reason = models.CharField(max_length=255, blank=True)
    biometric_consent_at = models.DateTimeField(null=True, blank=True)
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
        return self.kyc_approved

    @property
    def can_open_demo(self) -> bool:
        return True


class KYCDocument(models.Model):
    class Type(models.TextChoices):
        PASSPORT = "passport", "Passport"
        NATIONAL_ID = "national_id", "National ID card"
        DRIVING_LICENCE = "driving_licence", "Driving licence"
        PROOF_OF_ADDRESS = "proof_of_address", "Proof of address"
        SELFIE = "selfie", "Selfie"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="documents")
    doc_type = models.CharField(max_length=20, choices=Type.choices)
    # stored under MEDIA_ROOT/kyc/<client id>/ and served only through a staff/owner-checked view
    file = models.FileField(upload_to="kyc/%Y/%m/")
    original_name = models.CharField(max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    review_note = models.CharField(max_length=255, blank=True)
    expires_on = models.DateField(null=True, blank=True, help_text="Document expiry, if any")

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self) -> str:
        return f"{self.get_doc_type_display()} for {self.client}"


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
    last_balance = models.FloatField(null=True, blank=True)
    last_equity = models.FloatField(null=True, blank=True)
    last_credit = models.FloatField(null=True, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.login} ({self.get_kind_display()}, 1:{self.leverage})"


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


def openable_mappings(kind: str):
    """Group mappings a new account of this kind may be created in (set on the Group mapping page)."""
    return (GroupMapping.objects.filter(kind=kind, open_for_new_accounts=True, group__present_in_last_import=True)
            .select_related("group", "product", "default_leverage")
            .order_by("product__sort_order", "group__name"))


def active_leverages():
    return LeverageOption.objects.filter(active=True)
