"""Loads the broker's symbol list (exact symbol names, digits, profit currency, contract size) into the contract size table.

Writes only to ib_contractsize (never to a plan, rate, spread, group or client). Use --dry-run to see what it would do.
"""

import csv
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from ib.models import ContractSize

DEFAULT = Path(__file__).resolve().parents[2] / "data" / "contract_sizes.csv"
SOURCE = "All Symbol.xlsx (cross-checked with All symbol list with Contract Size.xlsx: no differences)"


class Command(BaseCommand):
    help = "Load ib/data/contract_sizes.csv into the contract size table."

    def add_arguments(self, parser):
        parser.add_argument("--file", default=str(DEFAULT))
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        path = Path(options["file"])
        if not path.exists():
            raise CommandError(f"{path} not found")
        with path.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        missing = [r["symbol"] for r in rows if not (r["contract_size"] or "").strip()]
        self.stdout.write(f"{len(rows)} symbols in the file; {len(missing)} without a contract size: {', '.join(missing) or 'none'}")
        if options["dry_run"]:
            self.stdout.write("Dry run: nothing was written.")
            return
        made = changed = 0
        for r in rows:
            size = (r["contract_size"] or "").strip()
            values = {"description": r["description"][:120], "digits": int(r["digits"]) if (r["digits"] or "").strip() else None,
                      "base_currency": r["base_currency"][:8], "profit_currency": r["profit_currency"][:8],
                      "contract_size": Decimal(size) if size else None, "kind": r["type"][:20], "source": SOURCE}
            obj, created = ContractSize.objects.update_or_create(symbol=r["symbol"], defaults=values)
            made += created
            changed += not created
        self.stdout.write(f"Loaded: {made} new, {changed} updated.")
