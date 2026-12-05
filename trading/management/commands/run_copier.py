"""python manage.py run_copier [--once] [--interval 5] [--execute]"""

import time

from django.core.management.base import BaseCommand

from trading.copier import run_once


class Command(BaseCommand):
    help = "Copy-trading engine. Dry run unless --execute (or CRM_COPIER_EXECUTE=1)."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--interval", type=int, default=5)
        parser.add_argument("--execute", action="store_true")

    def handle(self, *args, **opts):
        while True:
            r = run_once(execute=True if opts["execute"] else None)
            self.stdout.write(f"{'DRY RUN ' if r['dry_run'] else ''}strategies {r['strategies']} subs {r['subscriptions']} opened {r['opened']} closed {r['closed']} skipped {r['skipped']} errors {r['errors']} {r.get('error', '')}")
            if opts["once"]:
                break
            time.sleep(max(opts["interval"], 1))
