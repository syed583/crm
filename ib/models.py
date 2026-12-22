"""Introducing Broker (IB) programme: referral codes, commission plans, commissions per closed lot and per deposit, payouts."""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction
from core.private_storage import get_private_storage


def plan_rate(plan, symbol: str) -> Decimal:
    """USD per standard lot a plan pays for a symbol: an exact symbol beats a mask, which beats a family, which beats the base."""
    if plan is None:
        return Decimal("0")
    for r in sorted(plan.rates.all(), key=lambda r: (r.symbol_mask.startswith("@"), "*" in r.symbol_mask)):
        if r.matches(symbol):
            return r.per_lot
    return plan.per_lot


class IBPlan(models.Model):
    name = models.CharField(max_length=60, unique=True)
    per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="USD per closed standard lot traded by referred clients")
    deposit_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0"), help_text="% of each completed deposit by referred clients")
    description = models.CharField(max_length=300, blank=True, help_text="Shown to partners on their Partner page")
    cpa_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="One-off USD per referred client once their deposits reach the CPA minimum; 0 = off")
    cpa_min_deposit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"), help_text="Total completed deposits a referred client needs before the CPA is paid")
    min_payout = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="Automatic payout waits until pending commission reaches this amount")
    auto_payout = models.BooleanField(default=True, help_text="Pay commissions into the IB's MT5 account automatically when the commission job runs")
    markup_per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"),
                                         help_text="USD the company earns per standard lot from the spread markup. The rebates paid up one chain (plus spread earnings) may not exceed it; 0 = not set, not checked")
    active = models.BooleanField(default=True)
    owner_ib = models.ForeignKey("IBProfile", null=True, blank=True, on_delete=models.CASCADE, related_name="own_plans",
                                 help_text="Set for the rates a parent IB gave one sub-IB; empty for plans the Owner sets")

    def __str__(self) -> str:
        """For example 'TEST PLAN - rebate 5.00 USD per lot'; the share of deposits is added only when the plan pays one."""
        text = f"{self.name} - rebate {self.per_lot} USD per lot"
        if self.deposit_percent:
            text += f" + {self.deposit_percent}% of deposits"
        return text


class IBPlanRate(models.Model):
    """Per-lot rate for a symbol group inside a plan, e.g. XAU* 10 USD, *JPY 6 USD. The plan's own per-lot figure is the fallback."""
    plan = models.ForeignKey(IBPlan, on_delete=models.CASCADE, related_name="rates")
    symbol_mask = models.CharField(max_length=32, help_text="Exact symbol or a mask ending in * (XAU*, EUR*, *JPY)")
    per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    markup_per_lot = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                                         help_text="The company's markup in USD per lot for these symbols; empty = the plan's own figure")

    line = models.ForeignKey("RebateLine", null=True, blank=True, on_delete=models.CASCADE, related_name="compiled",
                             help_text="Set when the row was made from a rule line (symbol group); empty for rows from the older system")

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


class SymbolGroup(models.Model):
    """A named list of exact symbols (for example "Gold" or "Majors") that a rebate rule can price together."""
    name = models.CharField(max_length=60, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class SymbolGroupMember(models.Model):
    group = models.ForeignKey(SymbolGroup, on_delete=models.CASCADE, related_name="members")
    symbol = models.CharField(max_length=40, help_text="The exact symbol as the account's MT5 group names it (XAUUSD.c is not XAUUSD.cnt)")
    rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                               help_text="USD per standard lot for this symbol when a rule line pays this group as Custom rate per symbol")

    class Meta:
        ordering = ["symbol"]
        constraints = [models.UniqueConstraint(fields=["group", "symbol"], name="ib_symbolgroup_symbol_once")]

    def __str__(self) -> str:
        return f"{self.group.name}: {self.symbol}"


class RebateLine(models.Model):
    """One row of a rebate rule: a symbol group paid either one rate for all its symbols, or a rate per symbol."""
    class Mode(models.TextChoices):
        SAME = "same", "Same rebate for all"
        CUSTOM = "custom", "Custom rate per symbol"

    plan = models.ForeignKey(IBPlan, on_delete=models.CASCADE, related_name="lines")
    group = models.ForeignKey(SymbolGroup, on_delete=models.PROTECT, related_name="lines")
    mode = models.CharField(max_length=6, choices=Mode.choices, default=Mode.SAME)
    per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="USD per standard lot (used when the mode is Same rebate for all)")
    position = models.PositiveSmallIntegerField(default=0, help_text="When a symbol is in two lines of one rule, the later line wins")
    markup_per_lot = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                                         help_text="The company's markup in USD per standard lot for this symbol group; empty or 0 = not set, not checked")

    class Meta:
        ordering = ["plan", "position", "pk"]

    def __str__(self) -> str:
        return f"{self.plan.name}: {self.group.name} ({self.get_mode_display()})"


class RebateLineRate(models.Model):
    """The rate for one symbol of a Custom line."""
    line = models.ForeignKey(RebateLine, on_delete=models.CASCADE, related_name="symbol_rates")
    symbol = models.CharField(max_length=40)
    per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))

    class Meta:
        ordering = ["symbol"]
        constraints = [models.UniqueConstraint(fields=["line", "symbol"], name="ib_rebateline_symbol_once")]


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
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="children",
                               help_text="The IB above this one; empty for a top IB")
    can_invite = models.BooleanField(default=False, help_text="May invite sub-IBs and give them rates")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    plan = models.ForeignKey(IBPlan, null=True, blank=True, on_delete=models.PROTECT, help_text="The rebate rule; a rule with IBs on it cannot be deleted")
    payout_account = models.ForeignKey(TradingAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                       help_text="MT5 account that receives commissions")
    website = models.CharField(max_length=200, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    previous_broker = models.CharField(max_length=120, blank=True, help_text="Broker the applicant worked with as an IB")
    previous_clients = models.PositiveIntegerField(default=0, help_text="Clients the applicant says they have")
    trading_years = models.PositiveSmallIntegerField(default=0, help_text="Years the applicant has been trading")
    ib_since = models.DateField(null=True, blank=True, help_text="Month the applicant started working as an IB")
    monthly_lots = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Lots their clients trade in a month, as the applicant says")
    reject_reason = models.CharField(max_length=255, blank=True)
    payout_requested_at = models.DateTimeField(null=True, blank=True, help_text="Set when the partner asks for a payout")
    spread_option = models.ForeignKey(IBSpreadOption, null=True, blank=True, on_delete=models.SET_NULL, related_name="partners",
                                      help_text="Spread the IB chose for new clients")
    mt5_group = models.OneToOneField("mt5.MT5Group", null=True, blank=True, on_delete=models.PROTECT, related_name="ib_owner",
                                     help_text="The IB's own MT5 group: their clients' live accounts are placed there")
    account_types = models.ManyToManyField("mt5.GroupMapping", blank=True, related_name="+",
                                           help_text="The account types this IB's clients may open as real accounts; none ticked = all of them")
    markup = models.JSONField(default=dict, blank=True,
                              help_text="Spread markup in points per symbol family in the IB own group, for example forex 10 and gold 30")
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

    def rate_for(self, symbol: str) -> Decimal:
        return plan_rate(self.plan, symbol)

    @property
    def depth(self) -> int:
        """1 for a top IB, 2 for a sub-IB under it, and so on."""
        n, node, seen = 1, self, {self.pk}
        while node.parent_id and node.parent_id not in seen:
            seen.add(node.parent_id)
            node = node.parent
            n += 1
        return n

    def chain_up(self) -> list["IBProfile"]:
        """This IB, then the IB above it, up to the top."""
        out, node, seen = [], self, set()
        while node is not None and node.pk not in seen:
            out.append(node)
            seen.add(node.pk)
            node = node.parent
        return out

    def descendants(self) -> list["IBProfile"]:
        out, todo = [], list(self.children.all())
        while todo:
            node = todo.pop(0)
            out.append(node)
            todo += list(node.children.all())
        return out

    def available_qs(self):
        """Earnings that have passed the hold period (reversals count at once, so a correction is never held back)."""
        from core.models import Setting
        from core.parsing import safe_int
        hold = timezone.now() - timezone.timedelta(days=safe_int(Setting.get("ib_hold_days"), 0, 0))
        return self.commissions.filter(status=IBCommission.Status.PENDING).filter(
            models.Q(earned_at__lte=hold) | models.Q(kind=IBCommission.Kind.REVERSAL))

    def available_total(self) -> Decimal:
        return self.available_qs().aggregate(s=models.Sum("amount"))["s"] or Decimal("0")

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
        OVERRIDE = "override", "Sub-IB difference"
        REVERSAL = "reversal", "Reversal"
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
    level = models.PositiveSmallIntegerField(default=1, help_text="1 = the client's own IB; 2 and up = the IBs above it, who earn the difference")
    reversal_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversals")
    reason = models.CharField(max_length=200, blank=True)
    symbol = models.CharField(max_length=32, blank=True)
    source_commission = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="overrides")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    payout = models.ForeignKey("IBPayout", null=True, blank=True, on_delete=models.SET_NULL, related_name="commissions")
    earned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-earned_at"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.amount} for {self.ib.code}"


class IBAssignment(models.Model):
    """Which IB a client belongs to, and from when. A move never rewrites the past: old trades keep their old IB."""

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="ib_assignments")
    ib = models.ForeignKey(IBProfile, on_delete=models.PROTECT, related_name="assignments")
    effective_from = models.DateTimeField(default=timezone.now)
    effective_to = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=12, default="referral", help_text="referral, staff or invite")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["client", "effective_from"]


class IBParentLink(models.Model):
    """Who an IB's parent was, and from when, so a move of a whole branch keeps the earlier trades on the old path."""

    ib = models.ForeignKey(IBProfile, on_delete=models.CASCADE, related_name="parent_links")
    parent = models.ForeignKey(IBProfile, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    effective_from = models.DateTimeField(default=timezone.now)
    effective_to = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["ib", "effective_from"]


class IBInvitation(models.Model):
    """A parent IB's invitation for a new sub-IB, with the rates they are offered."""

    class Status(models.TextChoices):
        OPEN = "open", "Waiting"
        ACCEPTED = "accepted", "Accepted"
        CANCELLED = "cancelled", "Cancelled"

    parent = models.ForeignKey(IBProfile, on_delete=models.CASCADE, related_name="invitations")
    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True)
    country = models.CharField(max_length=60, blank=True)
    rates = models.JSONField(default=dict, help_text='{"base": "5", "@gold": "8"}: USD per lot offered')
    markups = models.JSONField(default=dict, blank=True, help_text='{"forex": 5, "gold": 10}: spread markup in points offered, per family')
    token_hash = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    expires_at = models.DateTimeField()
    accepted_by = models.OneToOneField(IBProfile, null=True, blank=True, on_delete=models.SET_NULL, related_name="invitation")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def usable(self) -> bool:
        return self.status == self.Status.OPEN and self.expires_at > timezone.now()


class IBTypeRate(models.Model):
    """USD per lot this IB earns (as the total of their level) on the accounts of one account type, in place of the rule's symbol rates for those
    accounts. The company sets it for a top IB; a parent IB sets it for a sub-IB and keeps the difference. Never above the IB above."""
    ib = models.ForeignKey(IBProfile, on_delete=models.CASCADE, related_name="type_rates")
    mapping = models.ForeignKey("mt5.GroupMapping", on_delete=models.CASCADE, related_name="+")
    per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ib", "mapping"], name="ib_type_rate_once")]

    def __str__(self) -> str:
        return f"{self.ib.code} / {self.mapping_id}: {self.per_lot} per lot"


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
    file = models.FileField(upload_to="ib_proof/%Y/%m/", storage=get_private_storage)      # encrypted on disk
    original_name = models.CharField(max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["uploaded_at"]

    def __str__(self) -> str:
        return f"Proof for {self.ib.code}: {self.original_name}"

    @property
    def is_pdf(self) -> bool:
        return self.file.name.lower().endswith(".pdf")


class ContractSize(models.Model):
    """One MT5 symbol exactly as the account's group names it (XAUUSD.c is 100 ounces, XAUUSD.cnt is 1: never use the base name).

    Loaded from the broker's symbol list (ib/data/contract_sizes.csv). A symbol with no contract size has it empty: nothing is
    calculated for it until a value is provided.
    """
    symbol = models.CharField(max_length=40, unique=True)
    description = models.CharField(max_length=120, blank=True)
    digits = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Price digits; one point is 10 to the power of minus this")
    base_currency = models.CharField(max_length=8, blank=True)
    profit_currency = models.CharField(max_length=8, blank=True, help_text="The currency the profit is paid in")
    contract_size = models.DecimalField(max_digits=18, decimal_places=5, null=True, blank=True)
    kind = models.CharField(max_length=20, blank=True)
    source = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["symbol"]

    def __str__(self) -> str:
        return f"{self.symbol}: {self.contract_size if self.contract_size is not None else 'no contract size'}"
