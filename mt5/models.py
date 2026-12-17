"""MT5 groups as read from the server, and the CRM's mapping of each group to a product.

Groups are never hardcoded (PRD 5B). They are imported from the step-1 probe
output or live from the Manager API, and admins map them here.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

BACKSLASH = chr(92)  # MT5 group names use backslashes, e.g. real\B\Std


# the leverage values the MT5 server offers (MT5 Manager, account Leverage list)
MT5_LEVERAGES = [1, 2, 3, 5, 10, 15, 20, 25, 33, 40, 50, 66, 75, 80, 100, 125, 150, 175, 200, 300, 400, 500, 1000, 5000]


MAX_LEVERAGE = 500          # the highest leverage the company offers: 1:500


class LeverageOption(models.Model):
    """Leverage values offered to clients. Editable in settings (PRD 5C)."""

    value = models.PositiveIntegerField(unique=True, help_text="e.g. 100 means 1:100")
    active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "value"]

    def __str__(self) -> str:
        return f"1:{self.value}"


class ProductTier(models.Model):
    """A product the broker sells, e.g. Silver, Gold, Platinum, Diamond."""

    name = models.CharField(max_length=60, unique=True)
    description = models.CharField(max_length=200, blank=True)
    spread_label = models.CharField("Spread", max_length=40, blank=True, help_text="Shown on the card, e.g. 1.5 PIPS. What is really charged is set on the MT5 group.")
    min_deposit = models.DecimalField("Minimum first deposit", max_digits=12, decimal_places=0, default=0)
    max_leverage = models.PositiveIntegerField("Highest leverage", null=True, blank=True, help_text="e.g. 500. Empty = no limit.")
    features = models.TextField(blank=True, help_text="One line per tick on the card.")
    active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    @property
    def feature_list(self) -> list[str]:
        return [line.strip() for line in self.features.splitlines() if line.strip()]

    def __str__(self) -> str:
        return self.name


class MT5Group(models.Model):
    """One group as the MT5 server reports it. Read-only from the CRM's point of view."""

    name = models.CharField(max_length=255, unique=True)
    currency = models.CharField(max_length=16, blank=True)
    company = models.CharField(max_length=255, blank=True)
    demo_leverage = models.PositiveIntegerField(null=True, blank=True)
    margin_call = models.FloatField(null=True, blank=True)
    margin_stop_out = models.FloatField(null=True, blank=True)
    permissions_flags = models.IntegerField(null=True, blank=True, help_text="MT5 group permission bits; bit 2 = clients may connect")
    account_count = models.PositiveIntegerField(default=0)
    open_positions = models.PositiveIntegerField(default=0)
    balance_total = models.FloatField(default=0.0, help_text="Sum over sampled accounts at import time")
    equity_total = models.FloatField(default=0.0, help_text="Sum over sampled accounts at import time")
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)
    present_in_last_import = models.BooleanField(default=True)
    symbols = models.JSONField(default=list, blank=True, help_text="Symbol names the group can trade, as last read from the server")
    symbols_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "MT5 group"

    def __str__(self) -> str:
        return self.name

    PERMISSION_ENABLE_CONNECTION = 2

    @property
    def connection_enabled(self) -> bool | None:
        """True/False from the group's permission flags, None if unknown (old import)."""
        if self.permissions_flags is None:
            return None
        return bool(self.permissions_flags & self.PERMISSION_ENABLE_CONNECTION)

    @property
    def path_parts(self) -> list[str]:
        return self.name.split(BACKSLASH)

    @property
    def top_level(self) -> str:
        return self.path_parts[0]

    @property
    def short_name(self) -> str:
        return self.path_parts[-1]


class GroupMapping(models.Model):
    """What a group means to the CRM: product, live/demo, book, leverage."""

    class Kind(models.TextChoices):
        UNASSIGNED = "unassigned", "Not set"
        LIVE = "live", "Live"
        DEMO = "demo", "Demo"
        COVERAGE = "coverage", "Coverage / LP"
        INTERNAL = "internal", "Internal / test"

    class Book(models.TextChoices):
        UNSET = "", "Not set"
        A = "A", "A-book"
        B = "B", "B-book"
        MIXED = "mixed", "Mixed (split)"

    group = models.OneToOneField(MT5Group, on_delete=models.CASCADE, related_name="mapping")
    product = models.ForeignKey(ProductTier, null=True, blank=True, on_delete=models.SET_NULL)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.UNASSIGNED)
    book = models.CharField(max_length=8, choices=Book.choices, default=Book.UNSET, blank=True)
    default_leverage = models.ForeignKey(LeverageOption, null=True, blank=True, on_delete=models.SET_NULL)
    open_for_new_accounts = models.BooleanField(
        default=False, help_text="New live/demo accounts may be created in this group"
    )
    notes = models.CharField(max_length=255, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["group__name"]

    def __str__(self) -> str:
        return f"{self.group.name} -> {self.product or 'unmapped'}"

    @property
    def is_mapped(self) -> bool:
        return self.product_id is not None and self.kind != self.Kind.UNASSIGNED

    @staticmethod
    def suggest_kind(group_name: str) -> str:
        top = group_name.split(BACKSLASH)[0].lower()
        lower = group_name.lower()
        if top.startswith("demo"):
            return GroupMapping.Kind.DEMO
        if top.startswith("coverage") or "coverage" in lower:
            return GroupMapping.Kind.COVERAGE
        if "test" in lower:
            return GroupMapping.Kind.INTERNAL
        if top.startswith("real"):
            return GroupMapping.Kind.LIVE
        return GroupMapping.Kind.UNASSIGNED

    @staticmethod
    def suggest_book(group_name: str) -> str:
        """Brokers often encode the book in the name: ...-A, ...-B, ...-10A90B. A group in an MX-B folder is B-book when its own name
        says nothing (the managers' groups there end in _Jain, _VR and so on)."""
        import re

        *folders, last = group_name.upper().split(BACKSLASH)
        if re.search(r"\d+A\d+B", last):
            return GroupMapping.Book.MIXED
        if last.endswith("-A") or last.endswith("_A"):
            return GroupMapping.Book.A
        if last.endswith("-B") or last.endswith("_B") or "MX-B" in folders:
            return GroupMapping.Book.B
        return GroupMapping.Book.UNSET


class ImportRun(models.Model):
    """One import of the group list, from the probe JSON or live from the server."""

    class Source(models.TextChoices):
        JSON = "json", "Verified JSON file"
        LIVE = "live", "Live Manager API"

    source = models.CharField(max_length=8, choices=Source.choices)
    ran_at = models.DateTimeField(auto_now_add=True)
    ok = models.BooleanField(default=False)
    group_count = models.PositiveIntegerField(default=0)
    account_count = models.PositiveIntegerField(default=0)
    new_groups = models.PositiveIntegerField(default=0)
    message = models.TextField(blank=True)
    server_name = models.CharField(max_length=120, blank=True, help_text="Name the MT5 server reports, shown to clients")
    ran_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-ran_at"]

    def __str__(self) -> str:
        return f"{self.get_source_display()} at {self.ran_at:%Y-%m-%d %H:%M} ({'ok' if self.ok else 'failed'})"
