"""manage.py fetch_tp: read the last days of LP deals from the trade bridge and show plain figures. Reads only; see portal/tp_api.py.

    manage.py fetch_tp                   one day, the platform in TP_PLATFORM_NAME
    manage.py fetch_tp --days 7 --save   a week, and keep the deals in logs/bridge-deals-<from>-<to>.json (git-ignored; it holds account logins)

Nothing is written to the database. The password and the token are never printed.
"""

import json
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from portal import tp_api
from portal.bridge import PLATFORM_TYPES, BridgeError


class Command(BaseCommand):
    help = "Read LP deals from the trade bridge (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=1, help="how many days back from now (1 to 31)")
        parser.add_argument("--platform", default="", help="platform name on the bridge; default TP_PLATFORM_NAME")
        parser.add_argument("--save", action="store_true", help="keep the deals in logs/bridge-deals-*.json")

    def handle(self, *args, **options):
        days = options["days"]
        if not 1 <= days <= 31:
            raise CommandError("--days must be from 1 to 31.")
        end = timezone.now().replace(tzinfo=None, microsecond=0)            # the bridge works in UTC
        start = end - timedelta(days=days)
        try:
            self.stdout.write(f"TP API version: {tp_api.version()}")
            found = tp_api.platforms()
            self.stdout.write("Platforms: " + (", ".join(f"{p.get('Name')} ({PLATFORM_TYPES.get(p.get('Type'), '?')})" for p in found) or "none"))
            platform = options["platform"] or settings.TP_PLATFORM_NAME
            if not platform:
                raise CommandError("Say which platform: --platform \"MT5 Live\", or set TP_PLATFORM_NAME in .env.")
            if found and platform not in {p.get("Name") for p in found}:
                raise CommandError(f"'{platform}' is not a platform on the bridge. Use a name from the list above.")
            rows = tp_api.in_days(lambda a, b: tp_api.deals(platform, a, b), start, end)
        except BridgeError as exc:
            raise CommandError(str(exc)) from None
        figures = tp_api.summary(rows)
        self.stdout.write(f"\n{platform}, {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} UTC")
        self.stdout.write(f"LP deals: {figures['deals']}")
        for label, key in (("By book (1 B-book LP, 2 A-book LP)", "book"), ("By order type", "order_type"), ("By LP", "lp")):
            self.stdout.write(f"{label}: " + (", ".join(f"{k} {v}" for k, v in sorted(figures[key].items())) or "none"))
        self.stdout.write(f"Broker profit as reported: {figures['broker_profit']:,.2f}   Trader profit as reported: {figures['trader_profit']:,.2f}")
        self.stdout.write(f"Execution markup, points added up: {figures['markup_points']:,.0f}   Average LP time: {figures['avg_lp_ms']} ms")
        self.stdout.write(f"Platform price when the order arrived vs the price it got, on {figures['with_both_prices']} deals: "
                          f"worse for the client {figures['worse_for_client']}, better {figures['better_for_client']}, same {figures['same_price']}")
        if options["save"]:
            folder = Path(settings.BASE_DIR) / "logs"
            folder.mkdir(exist_ok=True)
            target = folder / f"bridge-deals-{start:%Y%m%d}-{end:%Y%m%d}.json"
            target.write_text(json.dumps(rows, indent=1), encoding="utf-8")
            self.stdout.write(f"\nSaved {len(rows)} deals in {target}")
