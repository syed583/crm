"""python manage.py import_mt5_groups [--live] [--source PATH]"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from mt5.importer import ImportError_, fetch_live, import_groups, load_verified_json, record_failure


class Command(BaseCommand):
    help = "Import the MT5 group list from the verified JSON (default) or live from the Manager API (--live)."

    def add_arguments(self, parser):
        parser.add_argument("--live", action="store_true", help="read from the MT5 server using .env credentials")
        parser.add_argument("--source", type=Path, default=None, help="JSON file (default: settings.MT5_GROUPS_JSON)")

    def handle(self, *args, **opts):
        source = "live" if opts["live"] else "json"
        try:
            data = fetch_live() if opts["live"] else load_verified_json(opts["source"] or Path(settings.MT5_GROUPS_JSON))
        except ImportError_ as exc:
            record_failure(source, str(exc))
            raise CommandError(str(exc))
        run = import_groups(data, source)
        self.stdout.write(self.style.SUCCESS(run.message))
