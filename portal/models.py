from django.conf import settings
from django.db import models


class LPStatement(models.Model):
    """One day's figures from a liquidity provider's own statement, for the tally (until its API is connected)."""

    lp_name = models.CharField("Liquidity provider", max_length=60)
    day = models.DateField()
    lots = models.DecimalField("Lots traded", max_digits=14, decimal_places=2, default=0)
    result = models.DecimalField("Closed P/L after commission and swap (USD)", max_digits=14, decimal_places=2, default=0)
    equity = models.DecimalField("Equity at end of day (USD)", max_digits=16, decimal_places=2, null=True, blank=True)
    money = models.DecimalField("Money in or out (USD)", max_digits=16, decimal_places=2, default=0)
    by_symbol = models.JSONField(default=dict, blank=True)     # {instrument: [lots, result]}, only when read from a terminal
    source = models.CharField(max_length=10, default="typed")  # typed / terminal
    entered_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    entered_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-day", "lp_name"]
        unique_together = [("lp_name", "day")]

    def __str__(self) -> str:
        return f"{self.lp_name} {self.day}"


class LPSnapshot(models.Model):
    """The latest reading of an LP account from its MetaTrader terminal."""

    lp_name = models.CharField(max_length=60, unique=True)
    login = models.CharField(max_length=20, blank=True)
    balance = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    equity = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    floating = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    positions = models.JSONField(default=list, blank=True)
    symbols = models.JSONField(default=dict, blank=True)      # {name at this LP: lot size}, as traded or held
    offered = models.JSONField(default=dict, blank=True)      # {name: lot size} of every symbol the LP offers
    read_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["lp_name"]

    def __str__(self) -> str:
        return self.lp_name


class SymbolAlias(models.Model):
    """The owner's correction: this symbol name is that instrument."""

    symbol = models.CharField(max_length=40, unique=True)
    instrument = models.CharField(max_length=40)

    class Meta:
        ordering = ["symbol"]

    def __str__(self) -> str:
        return f"{self.symbol} = {self.instrument}"
