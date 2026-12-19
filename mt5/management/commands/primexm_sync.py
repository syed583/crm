"""manage.py primexm_sync --kind daily|weekly|manual: fetch the PrimeXM B2B account (read only), store the new rows, rebuild the daily statement, check it against PrimeXM's balance.

Daily at 03:00 Dubai:     manage.py primexm_sync --kind daily
Mondays at 03:30 Dubai:   manage.py primexm_sync --kind weekly      (fetches the last 14 days again and replaces them)
Running either twice gives the same data. Exit code 1 when the fetch failed (the old data stays). Settings come from .env: PXM_RABBIT_*, PXM_XSERVER_*, PRIMEXM_ACCOUNT, PRIMEXM_OPENING,
PRIMEXM_OPENING_LABEL, PRIMEXM_FUNDED_THROUGH. Nothing from those settings is printed.
"""

import sys

from django.core.management.base import BaseCommand

from mt5 import primexm_sync
from mt5.models import PrimexmFetch


class Command(BaseCommand):
    help = "Fetch the PrimeXM account (read only) and rebuild its daily statement."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--kind", choices=["daily", "weekly", "manual"], default="manual")

    def handle(self, *args, **o):
        w = self.stdout.write
        f = primexm_sync.run(o["kind"])
        stamp = f"{f.started_at:%Y-%m-%d %H:%M:%S} UTC"
        if not f.ok:
            w(f"{stamp} PrimeXM {f.kind} fetch FAILED: {f.error}. The last good data is kept.")
            sys.exit(1)
        w(f"{stamp} PrimeXM {f.kind} fetch OK, account {f.account}, from {f.window_from:%Y-%m-%d %H:%M} UTC")
        w(f"  wallet rows: {f.wallet_added} added, {f.wallet_total} stored; position rows: {f.position_added} added, {f.position_total} stored")
        w(f"  closing {f.closing:,.2f}; PrimeXM balance {f.live_balance:,.2f}; difference {f.difference:,.6f}" if f.live_balance is not None else f"  closing {f.closing:,.2f}; PrimeXM balance not given")
        w("  " + ("reconciles" if f.reconciles else "DOES NOT RECONCILE: " + ", ".join(f.summary.get("bad_days", [])) + f" (live difference {f.summary.get('live_difference')})"))
        for flag in f.summary.get("flags", []):
            w("  - " + flag)
