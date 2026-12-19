"""manage.py primexm_sync --kind daily|weekly|manual: import the export files of the inbox, fetch the PrimeXM B2B account (read only, for the balance check), rebuild the daily statement.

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
        inbox = (f.summary or {}).get("inbox") or {}
        if inbox.get("empty"):
            w(f"{stamp} NOTE: the inbox is empty, no PrimeXM export arrived.")
        for name in inbox.get("files", []):
            w(f"{stamp} export imported: {name} ({inbox.get('new_rows', 0)} new rows in this run)")
        for name in inbox.get("duplicates", []):
            w(f"{stamp} export already imported before, moved to done without importing: {name}")
        for e in inbox.get("errors", []):
            w(f"{stamp} EXPORT NOT IMPORTED (left in the inbox): {e}")
        if not f.ok:
            w(f"{stamp} PrimeXM {f.kind} fetch FAILED: {f.error}. The last good data is kept.")
            sys.exit(1)
        w(f"{stamp} PrimeXM {f.kind} fetch OK, account {f.account}, from {f.window_from:%Y-%m-%d %H:%M} UTC")
        w(f"  wallet rows: {f.wallet_added} added, {f.wallet_total} stored; position rows: {f.position_added} added, {f.position_total} stored")
        if f.closing is None:
            w("  no export imported yet: no day has figures (EXPORT MISSING)")
        else:
            w(f"  export closing {f.closing:,.2f}; PrimeXM balance {f.live_balance:,.2f}; difference {f.difference:,.6f}" if f.difference is not None else f"  export closing {f.closing:,.2f}; no API check for the newest day")
        if f.closing is not None:
            w("  " + ("reconciles" if f.reconciles else "DOES NOT RECONCILE: " + ", ".join(f.summary.get("bad_days", [])) + (f" (difference {f.difference:,.2f})" if f.difference is not None else "")))
        if f.summary.get("missing_days"):
            w("  EXPORT MISSING for: " + ", ".join(f.summary["missing_days"]))
        for flag in f.summary.get("flags", []):
            w("  - " + flag)
