"""python manage.py run_copier [--once] [--interval 5] [--execute]

Without --execute it follows the Turn copying on / off button, which is what the live service should do."""

import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from trading.copier import run_once


class Command(BaseCommand):
    help = "Copy-trading engine. Follows the on/off button on the Copy trading page; --execute copies whatever the button says."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--interval", type=int, default=5)
        parser.add_argument("--execute", action="store_true")

    def handle(self, *args, **opts):
        last_error = ""
        while True:
            try:
                r = run_once(execute=True if opts["execute"] else None)
            except Exception as exc:                  # a lost database or MT5 connection: try again, do not stop the service
                if opts["once"]:
                    raise
                r = None
                self.stderr.write(f"copier pass failed: {type(exc).__name__}: {exc}")
            finally:
                close_old_connections()
            # a service runs for months: write a line only when something happened, or a new problem
            if r is not None and (opts["once"] or r["opened"] or r["closed"] or r["errors"] or r.get("error", "") != last_error):
                self.stdout.write(f"{'COPYING OFF ' if r['dry_run'] else ''}strategies {r['strategies']} subs {r['subscriptions']} opened {r['opened']} closed {r['closed']} skipped {r['skipped']} errors {r['errors']} {r.get('error', '')}")
                last_error = r.get("error", "")
            if opts["once"]:
                break
            time.sleep(max(opts["interval"], 1))
