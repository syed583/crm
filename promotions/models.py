"""Offers: deposit bonuses applied automatically or claimed by the client. Rules are set by the Owner in the CRM."""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction
from mt5.models import ProductTier


class BonusRule(models.Model):
    class Mode(models.TextChoices):
        AUTO = "auto", "Automatic on deposit"
        CLAIM = "claim", "Client must claim"

    class Form(models.TextChoices):
        CREDIT = "credit", "Credit (can be removed later)"
        BONUS = "bonus", "Bonus (added to balance)"

    name = models.CharField(max_length=80)
    description = models.CharField(max_length=255, blank=True, help_text="Shown to clients on the Offers page")
    percent = models.DecimalField(max_digits=6, decimal_places=2, help_text="Bonus as % of the deposit, e.g. 30 = 30%")
    min_deposit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    max_bonus = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Cap per award; empty = no cap")
    mode = models.CharField(max_length=6, choices=Mode.choices, default=Mode.AUTO)
    form = models.CharField(max_length=6, choices=Form.choices, default=Form.CREDIT)
    product = models.ForeignKey(ProductTier, null=True, blank=True, on_delete=models.SET_NULL, help_text="Only accounts with this product; empty = all")
    once_per_client = models.BooleanField(default=True)
    requires_kyc = models.BooleanField(default=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-active", "name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.percent}%)"

    @property
    def is_live(self) -> bool:
        now = timezone.now()
        return self.active and (self.starts_at is None or self.starts_at <= now) and (self.ends_at is None or now <= self.ends_at)

    def applies_to(self, deposit: Transaction) -> tuple[bool, str]:
        if not self.is_live:
            return False, "offer not live"
        if deposit.type != Transaction.Type.DEPOSIT or deposit.status != Transaction.Status.COMPLETED:
            return False, "not a completed deposit"
        if deposit.account.kind != TradingAccount.Kind.LIVE:
            return False, "live accounts only"
        if deposit.amount < self.min_deposit:
            return False, f"deposit below minimum {self.min_deposit}"
        if self.product_id and deposit.account.product_id != self.product_id:
            return False, "other product"
        if self.requires_kyc and not deposit.client.kyc_approved:
            return False, "KYC not approved"
        if self.once_per_client and BonusAward.objects.filter(rule=self, client=deposit.client).exclude(status=BonusAward.Status.FAILED).exists():
            return False, "already used"
        return True, ""

    def amount_for(self, deposit_amount: Decimal) -> Decimal:
        amt = (Decimal(deposit_amount) * self.percent / Decimal("100")).quantize(Decimal("0.01"))
        if self.max_bonus is not None:
            amt = min(amt, self.max_bonus)
        return amt


class BonusAward(models.Model):
    class Status(models.TextChoices):
        CLAIMABLE = "claimable", "Waiting for the client to claim"
        AWARDED = "awarded", "Awarded"
        FAILED = "failed", "Failed on MT5"
        EXPIRED = "expired", "Expired"

    rule = models.ForeignKey(BonusRule, on_delete=models.PROTECT, related_name="awards")
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="bonus_awards")
    account = models.ForeignKey(TradingAccount, on_delete=models.PROTECT, related_name="bonus_awards")
    deposit = models.ForeignKey(Transaction, on_delete=models.PROTECT, related_name="bonus_awards_from")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    status = models.CharField(max_length=10, choices=Status.choices)
    bonus_transaction = models.OneToOneField(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="bonus_award")
    error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.rule.name}: {self.amount} to {self.account.login} ({self.status})"


class PromoCard(models.Model):
    """A box shown on the client home page: an offer, a bonus, an announcement. Managed by the Owner in Settings."""

    class Kind(models.TextChoices):
        OFFER = "offer", "Offer / bonus"
        NEWS = "news", "Announcement"
        PRODUCT = "product", "Product highlight"

    title = models.CharField(max_length=80)
    text = models.CharField(max_length=300, blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OFFER)
    badge = models.CharField(max_length=24, blank=True, help_text="Short label on the box, e.g. 30% BONUS, NEW, LIMITED")
    image_url = models.URLField(blank=True, help_text="Optional picture (https://...)")
    button_text = models.CharField(max_length=30, blank=True, default="Learn more")
    button_link = models.CharField(max_length=200, blank=True, help_text="Where the button goes: /client/money/, /client/offers/, or a full URL")
    rule = models.ForeignKey(BonusRule, null=True, blank=True, on_delete=models.SET_NULL, help_text="Link to a bonus rule so the box shows its terms")
    sort_order = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["sort_order", "-id"]

    def __str__(self) -> str:
        return self.title

    @property
    def is_live(self) -> bool:
        now = timezone.now()
        return self.active and (self.starts_at is None or self.starts_at <= now) and (self.ends_at is None or now <= self.ends_at)
