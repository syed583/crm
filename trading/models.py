"""Trading products on top of MT5 accounts: competitions, social (copy) trading and PAMM.

Design notes
- Competitions rank accounts by return on equity since joining, net of deposits and withdrawals made through the CRM.
- Social trading: a strategy is a client's live account. Followers subscribe with a volume ratio. The copier job
  mirrors the master's new and closed deals onto followers (see trading/copier.py). Performance fees are settled from
  followers' closed profit per period.
- PAMM: investors move money into the manager's master account and receive units at the current NAV per unit;
  redemptions return units x NAV minus the performance fee on profit. Allocation is by balance, not by trade splitting,
  so it works with a plain MT5 server (no server plugin).
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction


# ------------------------------------------------------------------ competitions

class Contest(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        OPEN = "open", "Open for joining"
        RUNNING = "running", "Running"
        FINISHED = "finished", "Finished"

    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    account_kind = models.CharField(max_length=8, choices=[("live", "Live accounts"), ("demo", "Demo accounts"), ("any", "Live or demo")], default="any")
    min_equity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"), help_text="Minimum equity to join")
    prize_text = models.CharField(max_length=255, blank=True, help_text="e.g. 1st 1000 USD, 2nd 500 USD, 3rd 250 USD")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-starts_at"]

    def __str__(self) -> str:
        return self.name

    @property
    def is_joinable(self) -> bool:
        return self.status in (self.Status.OPEN, self.Status.RUNNING) and timezone.now() < self.ends_at

    def leaderboard(self):
        return self.entries.select_related("client__user", "account").order_by("-last_return_pct", "joined_at")


class ContestEntry(models.Model):
    contest = models.ForeignKey(Contest, on_delete=models.CASCADE, related_name="entries")
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="contest_entries")
    account = models.ForeignKey(TradingAccount, on_delete=models.CASCADE, related_name="contest_entries")
    nickname = models.CharField(max_length=40, blank=True, help_text="Shown on the leaderboard instead of the real name")
    joined_at = models.DateTimeField(auto_now_add=True)
    start_equity = models.FloatField()
    last_equity = models.FloatField(null=True, blank=True)
    last_return_pct = models.FloatField(default=0.0)
    last_updated = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [("contest", "account")]

    def __str__(self) -> str:
        return f"{self.display_name} in {self.contest}"

    @property
    def display_name(self) -> str:
        if self.nickname:
            return self.nickname
        u = self.client.user
        if not u.first_name:
            return f"Trader {self.account.login % 1000}"
        return f"{u.first_name} {u.last_name[:1]}.".strip() if u.last_name else u.first_name


# ------------------------------------------------------------------ social trading

class Strategy(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="strategies")
    account = models.OneToOneField(TradingAccount, on_delete=models.CASCADE, related_name="strategy")
    name = models.CharField(max_length=60)
    description = models.TextField(blank=True)
    subscription_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="Fixed USD per 30 days per follower; 0 = none")
    fee_per_lot = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"), help_text="USD per lot copied onto the follower; 0 = none")
    max_followers = models.PositiveIntegerField(default=0, help_text="Capacity; 0 = unlimited")
    risk_level = models.CharField(max_length=6, choices=[("low", "Low"), ("medium", "Medium"), ("high", "High")], default="medium")
    high_water_mark = models.BooleanField(default=True, help_text="Performance fee only on profit above earlier losses (losses carry forward)")
    broker_share_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"), help_text="% of all fees kept by the broker; the rest goes to the strategy owner")
    terms = models.CharField(max_length=500, blank=True, help_text="Extra terms shown to followers")
    performance_fee_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("20"), help_text="% of followers' net profit per settlement period")
    min_follow_equity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("100"))
    public = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    # cached stats, refreshed by the stats job
    stat_return_30d = models.FloatField(default=0.0)
    stat_trades_30d = models.PositiveIntegerField(default=0)
    stat_win_rate = models.FloatField(default=0.0)
    stat_followers = models.PositiveIntegerField(default=0)
    stats_updated = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-stat_return_30d", "name"]
        verbose_name_plural = "strategies"

    def __str__(self) -> str:
        return f"{self.name} ({self.account.login})"


class Subscription(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Copying"
        STOPPED = "stopped", "Stopped"

    class Mode(models.TextChoices):
        RATIO = "ratio", "Fixed ratio of the master's volume"
        EQUITY = "equity", "Proportional to equity"

    strategy = models.ForeignKey(Strategy, on_delete=models.PROTECT, related_name="subscriptions")
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="subscriptions")
    account = models.ForeignKey(TradingAccount, on_delete=models.CASCADE, related_name="subscriptions")
    mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.EQUITY)
    ratio = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("1.00"), help_text="Used in ratio mode: 0.5 = half the master's lots")
    max_lot = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("5.00"))
    max_drawdown_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"), help_text="Stop copying when the follower's equity falls this % below its peak since following; 0 = off")
    start_equity = models.FloatField(null=True, blank=True)
    peak_equity = models.FloatField(null=True, blank=True)
    stop_reason = models.CharField(max_length=60, blank=True)
    carried_loss = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"), help_text="Loss carried forward under the high-water mark")
    settled_deal = models.BigIntegerField(default=0, help_text="Highest follower deal ticket already included in a fee settlement")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACTIVE)
    started_at = models.DateTimeField(auto_now_add=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    last_master_deal = models.BigIntegerField(default=0, help_text="Highest master deal ticket already processed")

    class Meta:
        unique_together = [("strategy", "account")]

    def __str__(self) -> str:
        return f"{self.account.login} follows {self.strategy.name}"


class CopyEvent(models.Model):
    """One mirrored action (or a dry-run of it) for audit."""

    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name="events")
    master_deal = models.BigIntegerField()
    action = models.CharField(max_length=10)  # open / close
    symbol = models.CharField(max_length=32)
    side = models.CharField(max_length=4)
    master_lots = models.FloatField()
    follower_lots = models.FloatField()
    executed = models.BooleanField(default=False, help_text="False = dry run or failed")
    result = models.CharField(max_length=255, blank=True)
    follower_ticket = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        unique_together = [("subscription", "master_deal", "action")]


class FeeSettlement(models.Model):
    """Performance fee charged to a follower for a period, paid to the strategy owner's account."""

    subscription = models.ForeignKey(Subscription, on_delete=models.PROTECT, related_name="settlements")
    period_start = models.DateTimeField()
    period_end = models.DateTimeField()
    net_profit = models.DecimalField(max_digits=14, decimal_places=2)
    fee = models.DecimalField(max_digits=14, decimal_places=2)
    performance_fee = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    subscription_fee = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    lot_fee = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    broker_fee = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"), help_text="Part of the fee kept by the broker")
    charge_tx = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    payout_tx = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    ok = models.BooleanField(default=False)
    error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


# ------------------------------------------------------------------ PAMM

class PammFund(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        OPEN = "open", "Open to investors"
        CLOSED = "closed", "Closed"

    manager = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="pamm_funds")
    master_account = models.OneToOneField(TradingAccount, on_delete=models.PROTECT, related_name="pamm_fund")
    name = models.CharField(max_length=60)
    description = models.TextField(blank=True)
    performance_fee_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("20"))
    management_fee_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"), help_text="Annual % of invested value, charged pro-rata at redemption")
    min_investment = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("100"))
    lockin_days = models.PositiveIntegerField(default=0, help_text="Investors cannot redeem before this many days; 0 = any time")
    max_fund_equity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"), help_text="Stop accepting money above this fund equity; 0 = no limit")
    terms = models.CharField(max_length=500, blank=True, help_text="Extra terms shown to investors")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    total_units = models.DecimalField(max_digits=20, decimal_places=6, default=Decimal("0"))
    last_nav = models.FloatField(default=1.0, help_text="Equity per unit at the last update")
    last_equity = models.FloatField(default=0.0)
    nav_updated = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"PAMM {self.name} ({self.master_account.login})"


class PammInvestment(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Invested"
        REDEEMED = "redeemed", "Redeemed"
        FAILED = "failed", "Failed"

    fund = models.ForeignKey(PammFund, on_delete=models.PROTECT, related_name="investments")
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="pamm_investments")
    source_account = models.ForeignKey(TradingAccount, on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    units = models.DecimalField(max_digits=20, decimal_places=6, default=Decimal("0"))
    nav_in = models.FloatField(default=1.0)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACTIVE)
    invest_out_tx = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    invest_in_tx = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    redeemed_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    redeemed_fee = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    redeemed_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.client} in {self.fund.name}: {self.amount}"
