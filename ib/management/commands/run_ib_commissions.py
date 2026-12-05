"""python manage.py run_ib_commissions [--days 2] [--no-payout]   (schedule daily with Windows Task Scheduler)"""

from django.core.management.base import BaseCommand

from ib.services import run_commissions


class Command(BaseCommand):
    help = "Record per-lot IB commissions from MT5 closed trades and pay pending commissions into IB accounts."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=2, help="how many days of deal history to scan (default 2)")
        parser.add_argument("--no-payout", action="store_true")

    def handle(self, *args, **opts):
        r = run_commissions(days=opts["days"], payout=not opts["no_payout"])
        self.stdout.write(f"IBs {r['ibs']}, accounts {r['accounts']}, closed deals seen {r['deals']}, new commissions {r['commissions']}")
        for code, msg in r["payouts"]:
            self.stdout.write(f"  payout {code}: {msg}")
        if r["error"]:
            self.stderr.write(r["error"])
