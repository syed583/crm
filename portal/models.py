from django.conf import settings
from django.db import models


class LPStatement(models.Model):
    """One day's figures from a liquidity provider's own statement, for the tally (until its API is connected)."""

    lp_name = models.CharField("Liquidity provider", max_length=60)
    day = models.DateField()
    lots = models.DecimalField("Lots traded", max_digits=14, decimal_places=2, default=0)
    result = models.DecimalField("Closed P/L after commission and swap (USD)", max_digits=14, decimal_places=2, default=0)
    equity = models.DecimalField("Equity at end of day (USD)", max_digits=16, decimal_places=2, null=True, blank=True)
    entered_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    entered_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-day", "lp_name"]
        unique_together = [("lp_name", "day")]

    def __str__(self) -> str:
        return f"{self.lp_name} {self.day}"
