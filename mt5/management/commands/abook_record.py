"""Keep (or only show) the A-book record of finished days: python manage.py abook_record --days 2026-12-22,2026-12-23 [--show] [--force].
--show reads and prints only, nothing is kept. Without --force a day that is kept already stays as it is. Reads MT5/PrimeXM only; writes only the record file."""
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from mt5 import abook_days


class Command(BaseCommand):
    help = "Keep the A-book record of finished days (read only toward MT5 and PrimeXM)."

    def add_arguments(self, parser):
        parser.add_argument("--days", required=True, help="comma separated dates, e.g. 2026-12-22,2026-12-23")
        parser.add_argument("--show", action="store_true", help="print the figures and the check, keep nothing")
        parser.add_argument("--force", action="store_true", help="make a kept day again on purpose")

    def handle(self, *args, **opts):
        w = self.stdout.write
        try:
            days = [date.fromisoformat(d.strip()) for d in opts["days"].split(",") if d.strip()]
        except ValueError:
            raise CommandError("--days must be dates like 2026-12-23, separated by commas")
        for day in days:
            sheet = abook_days.sheet_for(day)
            w(f"{day}")
            for l in sheet["lp"]["lines"]:
                w(f"  LP     {l['label']:<7} credit {l['credit']}  equity {l['equity']}  investment {l['investment']}  total {l['total']}")
            if sheet["clients"]:
                for l in sheet["clients"]["lines"]:
                    w(f"  CLIENT {l['label']:<7} credit {l['credit']:,.2f}  equity {l['equity']:,.2f}  balance {l['balance']:,.2f}")
            w(f"  net profit {sheet['net']}")
            if opts["show"]:
                continue
            w("  " + abook_days.save_day(day, force=opts["force"], sheet=sheet))
            rec = abook_days.record_for(day)
            if rec:
                red = [r for r in abook_days.check_record(rec, abook_days.sheet_for(day, fresh_clients=True)) if r["red"]]
                w(f"  check against MT5 now: {'every figure within 1.00 USD' if not red else str(len(red)) + ' figure(s) differ by more than 1.00 USD'}")
        w("Nothing at MT5 or PrimeXM was changed.")
