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


class LPSnapshot(models.Model):
    """One fetch of the deal history of every coverage (LP) account for a range of server days. The statement page reads only the deals stored under
    one snapshot, so the same dates always give the same figures until a new snapshot is taken. status "requested" = the web page asked and the
    collector (the scheduled task that can start MT5) has not fetched it yet."""

    REQUESTED, DONE = "requested", "done"
    start = models.DateField()
    end = models.DateField()
    status = models.CharField(max_length=10, default=DONE)
    requested_at = models.DateTimeField(auto_now_add=True)
    taken_at = models.DateTimeField(null=True, blank=True, help_text="When the deals were fetched: the snapshot time shown on the page")
    accounts = models.JSONField(default=list, help_text="One entry per coverage account: name, login, currency, ok, error, deal count. Never a password")
    client_match = models.JSONField(default=dict, help_text="How the LP deals were matched to client accounts (or why they were not)")

    class Meta:
        ordering = ["-taken_at", "-id"]
        indexes = [models.Index(fields=["start", "end", "status"])]

    def __str__(self) -> str:
        return f"{self.start} to {self.end} ({self.status})"


class LPDeal(models.Model):
    """One deal of a coverage account, as MT5 recorded it, kept under a snapshot. Money is in the coverage account's currency."""

    snapshot = models.ForeignKey(LPSnapshot, on_delete=models.CASCADE, related_name="deals")
    coverage_n = models.PositiveSmallIntegerField()
    coverage_name = models.CharField(max_length=80)
    coverage_login = models.BigIntegerField()
    ticket = models.BigIntegerField()
    position_id = models.BigIntegerField(default=0)
    deal_time = models.BigIntegerField(help_text="Seconds on the MT5 server's clock, as MT5 gives them")
    day = models.DateField(help_text="The server day of the deal")
    deal_type = models.SmallIntegerField(help_text="0 buy, 1 sell, 2 balance, 3 credit, others are charges and corrections")
    symbol = models.CharField(max_length=40, blank=True)
    volume = models.FloatField(default=0)
    price = models.FloatField(default=0)
    profit = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    swap = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    commission = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    fee = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    comment = models.CharField(max_length=120, blank=True)
    external_id = models.CharField(max_length=80, blank=True)
    client_login = models.BigIntegerField(null=True, blank=True, help_text="The client account this deal was hedged for, when it could be matched")
    client_commission = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True, help_text="What the client was charged on the matched deal")
    client_swap = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["snapshot", "coverage_n", "ticket"], name="lpdeal_once_per_snapshot")]
        indexes = [models.Index(fields=["snapshot", "coverage_n"])]

    @property
    def direction(self) -> str:
        return {0: "buy", 1: "sell"}.get(self.deal_type, "")

    @property
    def is_trade(self) -> bool:
        return self.deal_type in (0, 1)


class PrimexmRow(models.Model):
    """One wallet row of the PrimeXM B2B account, as PrimeXM gives it. `seq` is PrimeXM's own sequence number: the same row is never stored twice. Money is in the account currency."""

    account = models.CharField(max_length=60)
    seq = models.IntegerField()
    time = models.DateTimeField(help_text="UTC, to the millisecond")
    wallet = models.CharField(max_length=20, help_text="USD (cash: deposits, commission), pl (daily profit adjustments), swap")
    type = models.CharField(max_length=20, help_text="API, COMMISSION, PL, SWAP as PrimeXM names them")
    currency = models.CharField(max_length=8, blank=True)
    balance = models.DecimalField(max_digits=34, decimal_places=12, help_text="Balance of this wallet after the row")
    amount = models.DecimalField(max_digits=34, decimal_places=12, default=0, help_text="The change of the wallet at this row: its balance minus the balance after the previous row of the wallet")
    comment = models.CharField(max_length=300, blank=True)
    ticket = models.CharField(max_length=40, blank=True)
    prev = models.IntegerField(default=-1, help_text="Sequence number of the previous row of the same wallet (-1 = the first)")
    position_seq = models.IntegerField(default=-1)
    hidden_before = models.IntegerField(default=0, help_text="Rows PrimeXM did not give (they share a millisecond with a later row) since the previous row of this wallet: the change of this row includes them")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["account", "seq"], name="primexmrow_once")]
        indexes = [models.Index(fields=["account", "time"])]
        ordering = ["seq"]


class PrimexmPosition(models.Model):
    """One position-history row of the PrimeXM account (a trade or a daily profit adjustment). Used to count the wallet rows that cannot be read one by one."""

    account = models.CharField(max_length=60)
    seq = models.IntegerField()
    time = models.DateTimeField()
    symbol = models.CharField(max_length=40, blank=True)
    mode = models.SmallIntegerField(default=0)
    comment = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["account", "seq"], name="primexmposition_once")]
        indexes = [models.Index(fields=["account", "time"])]
        ordering = ["seq"]


class PrimexmFetch(models.Model):
    """One run of the PrimeXM job (daily, weekly or by hand): what it fetched, the closing it built, and the check against PrimeXM's own balance. Never holds a setting or a password."""

    DAILY, WEEKLY, MANUAL = "daily", "weekly", "manual"
    account = models.CharField(max_length=60)
    kind = models.CharField(max_length=10, default=MANUAL)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    ok = models.BooleanField(default=False)
    error = models.TextField(blank=True)
    wallet_added = models.IntegerField(default=0)
    position_added = models.IntegerField(default=0)
    wallet_total = models.IntegerField(default=0)
    position_total = models.IntegerField(default=0)
    window_from = models.DateTimeField(null=True, blank=True)
    live_balance = models.DecimalField(max_digits=24, decimal_places=8, null=True, blank=True, help_text="The account balance PrimeXM reported when it was read")
    closing = models.DecimalField(max_digits=24, decimal_places=8, null=True, blank=True)
    difference = models.DecimalField(max_digits=24, decimal_places=8, null=True, blank=True, help_text="Our closing minus PrimeXM's balance")
    reconciles = models.BooleanField(null=True)
    summary = models.JSONField(default=dict, help_text="Opening, label, totals, flags of the statement built from this run")

    class Meta:
        ordering = ["-started_at", "-id"]


class PrimexmDay(models.Model):
    """One day of the PrimeXM statement, rebuilt from the stored rows after every successful fetch. Days that were not fetched have no row here: they are not shown as zeros."""

    account = models.CharField(max_length=60)
    day = models.DateField(help_text="UTC day (the PrimeXM day closes at 22:00 UTC)")
    opening = models.DecimalField(max_digits=24, decimal_places=8)
    pnl = models.DecimalField(max_digits=24, decimal_places=8, default=0)
    commission = models.DecimalField(max_digits=24, decimal_places=8, default=0)
    swap = models.DecimalField(max_digits=24, decimal_places=8, default=0)
    compensation = models.DecimalField(max_digits=24, decimal_places=8, default=0)
    deposits = models.DecimalField(max_digits=24, decimal_places=8, default=0)
    in_opening = models.DecimalField(max_digits=24, decimal_places=8, default=0)
    unread = models.DecimalField(max_digits=24, decimal_places=8, default=0, help_text="Rows PrimeXM does not let us read one by one, known only as a total")
    other = models.DecimalField(max_digits=24, decimal_places=8, default=0)
    closing = models.DecimalField(max_digits=24, decimal_places=8)
    wallet_total = models.DecimalField(max_digits=24, decimal_places=8, null=True, blank=True, help_text="The wallet balances PrimeXM reports for the end of this day, added")
    reconciles = models.BooleanField(default=True)
    row_count = models.IntegerField(default=0)
    merged = models.IntegerField(default=0, help_text="Rows of this day that include the change of rows PrimeXM did not give one by one: the day's split is not exact, the totals are")
    withdrawals = models.DecimalField(max_digits=24, decimal_places=8, default=0)
    status = models.CharField(max_length=20, default="ok", help_text="ok, mismatch (does not reconcile), api_unconfirmed, missing (no export yet), after_missing, no_activity")
    note = models.CharField(max_length=200, blank=True, help_text="What the check of this day found, in words")
    has_export = models.BooleanField(default=True, help_text="False: no export covers this day, so no figure of it is shown")
    api_closing = models.DecimalField(max_digits=24, decimal_places=8, null=True, blank=True, help_text="The closing PrimeXM's API gives for this day, where it can say it exactly")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["account", "day"], name="primexmday_once")]
        ordering = ["day"]


class PrimexmExportRow(models.Model):
    """One row of the PrimeXM wallet export (the CSV the user drops in the inbox): every row, with its own change (`Amount`). This is the source of the daily split; the API rows
    (PrimexmRow) only check the balance. The same sequence number is never stored twice: a later export of the same rows replaces them."""

    account = models.CharField(max_length=60)
    seq = models.IntegerField()
    time = models.DateTimeField(help_text="UTC, to the millisecond")
    wallet = models.CharField(max_length=20)
    type = models.CharField(max_length=20)
    currency = models.CharField(max_length=8, blank=True)
    balance = models.DecimalField(max_digits=34, decimal_places=12)
    amount = models.DecimalField(max_digits=34, decimal_places=12)
    comment = models.CharField(max_length=300, blank=True)
    ticket = models.CharField(max_length=40, blank=True)
    prev = models.IntegerField(default=-1)
    position_seq = models.IntegerField(default=-1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["account", "seq"], name="primexmexportrow_once")]
        indexes = [models.Index(fields=["account", "time"])]
        ordering = ["seq"]


class PrimexmImport(models.Model):
    """One export file that was imported. The hash of its content is unique: the same file is never imported twice, whatever it is called."""

    sha256 = models.CharField(max_length=64, unique=True)
    filename = models.CharField(max_length=200)
    account = models.CharField(max_length=60)
    imported_at = models.DateTimeField()
    rows = models.IntegerField(default=0)
    rows_new = models.IntegerField(default=0)
    first_day = models.DateField()
    last_day = models.DateField()

    class Meta:
        ordering = ["-imported_at", "-id"]
