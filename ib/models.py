"""Introducing Broker (IB) programme: referral codes, commission plans, commissions per closed lot and per deposit, payouts."""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction


class IBPlan(models.Model):
    name = models.CharField(max_length=60, unique=True)
    per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="USD per closed standard lot traded by referred clients")
    deposit_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0"), help_text="% of each completed deposit by referred clients")
    auto_payout = models.BooleanField(default=True, help_text="Pay commissions into the IB's MT5 account automatically when the commission job runs")
    active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.per_lot}/lot, {self.deposit_percent}% deposits)"


class IBProfile(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"

    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="ib")
    code = models.CharField(max_length=16, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    plan = models.ForeignKey(IBPlan, null=True, blank=True, on_delete=models.SET_NULL)
    payout_account = models.ForeignKey(TradingAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                       help_text="MT5 account that receives commissions")
    website = models.CharField(max_length=200, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    def __str__(self) -> str:
        return f"IB {self.code} ({self.client})"

    @staticmethod
    def new_code() -> str:
        import secrets
        import string
        alphabet = string.ascii_uppercase + string.digits
        while True:
            code = "".join(secrets.choice(alphabet) for _ in range(8))
            if not IBProfile.objects.filter(code=code).exists():
                return code

    @property
    def referred_clients(self):
        return Client.objects.filter(referred_by=self)

    def pending_total(self) -> Decimal:
        return self.commissions.filter(status=IBCommission.Status.PENDING).aggregate(s=models.Sum("amount"))["s"] or Decimal("0")

    def paid_total(self) -> Decimal:
        return self.commissions.filter(status=IBCommission.Status.PAID).aggregate(s=models.Sum("amount"))["s"] or Decimal("0")


class IBCommission(models.Model):
    class Kind(models.TextChoices):
        LOT = "lot", "Per lot"
        DEPOSIT = "deposit", "Deposit share"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending payout"
        PAID = "paid", "Paid"
        FAILED = "failed", "Payout failed"

    ib = models.ForeignKey(IBProfile, on_delete=models.PROTECT, related_name="commissions")
    source_client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="+")
    source_account = models.ForeignKey(TradingAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    reference = models.CharField(max_length=40, unique=True, help_text="deal:<ticket> or tx:<id>; stops double counting")
    lots = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal("0"))
    base_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"), help_text="Deposit amount for deposit-share commissions")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    payout = models.ForeignKey("IBPayout", null=True, blank=True, on_delete=models.SET_NULL, related_name="commissions")
    earned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-earned_at"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.amount} for {self.ib.code}"


class IBPayout(models.Model):
    ib = models.ForeignKey(IBProfile, on_delete=models.PROTECT, related_name="payouts")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    account = models.ForeignKey(TradingAccount, on_delete=models.PROTECT, related_name="+")
    transaction = models.OneToOneField(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="ib_payout")
    ok = models.BooleanField(default=False)
    error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Payout {self.amount} to {self.ib.code} ({'ok' if self.ok else 'failed'})"
