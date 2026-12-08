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
    description = models.CharField(max_length=300, blank=True, help_text="Shown to partners on their Partner page")
    level2_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"), help_text="% of a sub-IB's commissions paid to the IB who referred that sub-IB (level 2)")
    level3_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"), help_text="% paid one level further up (level 3)")
    cpa_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="One-off USD per referred client once their deposits reach the CPA minimum; 0 = off")
    cpa_min_deposit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"), help_text="Total completed deposits a referred client needs before the CPA is paid")
    min_payout = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="Automatic payout waits until pending commission reaches this amount")
    auto_payout = models.BooleanField(default=True, help_text="Pay commissions into the IB's MT5 account automatically when the commission job runs")
    active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.per_lot}/lot, {self.deposit_percent}% deposits)"


class IBPlanRate(models.Model):
    """Per-lot rate for a symbol group inside a plan, e.g. XAU* 10 USD, *JPY 6 USD. The plan's own per-lot figure is the fallback."""
    plan = models.ForeignKey(IBPlan, on_delete=models.CASCADE, related_name="rates")
    symbol_mask = models.CharField(max_length=32, help_text="Exact symbol or a mask ending in * (XAU*, EUR*, *JPY)")
    per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))

    class Meta:
        ordering = ["plan", "symbol_mask"]

    def __str__(self) -> str:
        return f"{self.plan.name}: {self.symbol_mask} = {self.per_lot}/lot"

    @property
    def label(self) -> str:
        from mt5.instruments import CATEGORIES
        return dict(CATEGORIES).get(self.symbol_mask[1:], self.symbol_mask) if self.symbol_mask.startswith("@") else self.symbol_mask

    def matches(self, symbol: str) -> bool:
        if self.symbol_mask.startswith("@"):                      # a whole family: @gold, @forex ...
            from mt5.instruments import category
            return category(symbol or "") == self.symbol_mask[1:]
        m, s = self.symbol_mask.upper(), (symbol or "").upper()
        if m.startswith("*") and m.endswith("*"):
            return m.strip("*") in s
        if m.endswith("*"):
            return s.startswith(m[:-1])
        if m.startswith("*"):
            return s.endswith(m[1:])
        return s == m


class IBSpreadOption(models.Model):
    """A spread level an IB can choose for the clients who join through them.

    The markup itself lives in the MT5 group's symbol settings; this records which group carries it and what the IB earns per lot.
    """
    name = models.CharField(max_length=60, help_text="Shown to partners, e.g. Standard +10")
    markup_points = models.PositiveIntegerField(default=0, help_text="Points added to the spread in that MT5 group")
    usd_per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="USD the IB earns per closed lot from the spread")
    group = models.OneToOneField("mt5.MT5Group", on_delete=models.PROTECT, related_name="ib_spread", help_text="MT5 group where referred clients' live accounts are opened")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["markup_points", "name"]

    def __str__(self) -> str:
        return f"{self.name} (+{self.markup_points} points, {self.usd_per_lot} USD per lot)"


class IBProfile(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"
        REJECTED = "rejected", "Not accepted"

    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="ib")
    code = models.CharField(max_length=16, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    plan = models.ForeignKey(IBPlan, null=True, blank=True, on_delete=models.SET_NULL)
    payout_account = models.ForeignKey(TradingAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                       help_text="MT5 account that receives commissions")
    website = models.CharField(max_length=200, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    previous_broker = models.CharField(max_length=120, blank=True, help_text="Broker the applicant worked with as an IB")
    previous_clients = models.PositiveIntegerField(default=0, help_text="Clients the applicant says they have")
    reject_reason = models.CharField(max_length=255, blank=True)
    payout_requested_at = models.DateTimeField(null=True, blank=True, help_text="Set when the partner asks for a payout")
    spread_option = models.ForeignKey(IBSpreadOption, null=True, blank=True, on_delete=models.SET_NULL, related_name="partners",
                                      help_text="Spread the IB chose for new clients")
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
    def parent(self):
        """The IB who referred this IB's client (for level-2 and level-3 shares)."""
        p = self.client.referred_by
        return p if p is not None and p.status == IBProfile.Status.ACTIVE and p.pk != self.pk else None

    def rate_for(self, symbol: str) -> Decimal:
        if self.plan is None:
            return Decimal("0")
        # an exact symbol beats a mask, which beats a family
        for r in sorted(self.plan.rates.all(), key=lambda r: (r.symbol_mask.startswith("@"), "*" in r.symbol_mask)):
            if r.matches(symbol):
                return r.per_lot
        return self.plan.per_lot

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
        CPA = "cpa", "CPA (funded client)"
        OVERRIDE = "override", "Sub-IB share"
        SPREAD = "spread", "Spread share"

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
    level = models.PositiveSmallIntegerField(default=1, help_text="1 = the client's own IB; 2 and 3 = shares paid to the IBs above")
    symbol = models.CharField(max_length=32, blank=True)
    source_commission = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="overrides")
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
    account = models.ForeignKey(TradingAccount, null=True, blank=True, on_delete=models.PROTECT, related_name="+", help_text="Empty = paid into the CRM wallet")
    transaction = models.OneToOneField(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="ib_payout")
    ok = models.BooleanField(default=False)
    error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Payout {self.amount} to {self.ib.code} ({'ok' if self.ok else 'failed'})"


class IBProof(models.Model):
    """A screenshot or PDF an applicant gave to show their work as an IB. Seen by staff only."""
    ib = models.ForeignKey(IBProfile, on_delete=models.CASCADE, related_name="proofs")
    file = models.FileField(upload_to="ib_proof/%Y/%m/")
    original_name = models.CharField(max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["uploaded_at"]

    def __str__(self) -> str:
        return f"Proof for {self.ib.code}: {self.original_name}"

    @property
    def is_pdf(self) -> bool:
        return self.file.name.lower().endswith(".pdf")
