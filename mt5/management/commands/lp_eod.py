"""manage.py lp_eod --date 2026-12-14 [--refresh]: the end of day of every LP coverage account for one server day, the same figures as the LP page. Read only.

    manage.py lp_eod --date 2026-12-14
    manage.py lp_eod --save-snapshots        keep a reading of every account now (the job loop does this by itself)
"""

from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from mt5 import coverage_eod


def _n(v):
    return "not available" if v is None else f"{v:,.2f}"


class Command(BaseCommand):
    help = "End of day of the LP coverage accounts for one day (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--date", default="", help="the server day, YYYY-MM-DD (default: today)")
        parser.add_argument("--from", dest="start", default="", help="first server day of a range, YYYY-MM-DD (with --to)")
        parser.add_argument("--to", dest="end", default="", help="last server day of a range, YYYY-MM-DD (default: today)")
        parser.add_argument("--if-due", action="store_true", help="with --collect: do the regular round only if the last one was ten minutes ago (for a task every 2 minutes)")
        parser.add_argument("--refresh", action="store_true", help="read MT5 again even if the day was kept")
        parser.add_argument("--pin-shift", default="", metavar="LOGIN=AMOUNT", help='set the remembered opening shift of one account, e.g. --pin-shift "80284=-70" (the figure the page showed as "before it is not counted" while MT5 gave the whole deal history)')
        parser.add_argument("--save-snapshots", action="store_true", help="only keep a reading of every account now")
        parser.add_argument("--collect", action="store_true", help="read MT5 and keep today's and yesterday's rows and a reading of every account (for a scheduled task)")

    def handle(self, *args, **opts):
        w = self.stdout.write
        if opts["collect"]:
            from mt5 import lp_statement
            try:
                w(lp_statement.process_requests())        # snapshots the LP statement page asked for (each reads the deal history of every coverage account, read only)
            except Exception as exc:                      # whatever goes wrong there must not stop the regular round below
                w(f"LP statement: failed ({type(exc).__name__}: {exc})")
            w(coverage_eod.collect(if_due=opts["if_due"]))
            return
        if opts["pin_shift"]:
            try:
                login, amount = opts["pin_shift"].split("=")
                w(coverage_eod.pin_shift(int(login.strip()), float(amount.replace(",", ""))))
            except ValueError:
                raise CommandError('--pin-shift must look like "80284=-70"') from None
            return
        if opts["save_snapshots"]:
            w(coverage_eod.take_snapshots(force=True))
            return
        try:
            end = date.fromisoformat(opts["end"] or opts["date"]) if (opts["end"] or opts["date"]) else timezone.localdate()
            start = date.fromisoformat(opts["start"]) if opts["start"] else end
        except ValueError:
            raise CommandError("The dates are YYYY-MM-DD.") from None
        if start > end or (end - start).days >= coverage_eod.MAX_DAYS:
            raise CommandError(f"--from must not be after --to, and at most {coverage_eod.MAX_DAYS} days.")
        res = coverage_eod.period_figures(start, end, refresh=opts["refresh"])
        w(res["window"])
        for p in res["problems"]:
            w(f"PROBLEM: {p}")
        for r in res["rows"]:
            w("")
            w(f"[{r['n']}] {r['name']}  login {r['login']}  server {r['server']}")
            if not r["ok"]:
                w(f"    NOT READ: {r['error']}")
                continue
            w(f"    balance at the start {r['opening_balance']:,.2f}, at the end {r['closing_balance']:,.2f} {r['currency']}")
            if r.get("opening_set"):
                o = r["opening_set"]
                w("    " + (f"opening set in .env to {o['amount']:,.2f} on {o['day']}: {r['excluded']:,.2f} before it is not counted (taken off the balance and the equity)" if o["applied"]
                            else f"opening of {o['day']} is set in .env but these days end before it: not applied"))
            w(f"    end of day: equity {_n(r['equity'])}, floating {_n(r['floating'])}, open positions {r['positions_count'] if r['positions_count'] is not None else 'not available'}"
              f" ({r['positions_lots'] if r['positions_lots'] is not None else 'not available'} lots)  [{r['eod']}]")
            w(f"    closed {r['closed_trades']} trades, {r['closed_lots']:.2f} lots: profit {r['gross_profit']:,.2f}, swap {r['swap']:,.2f}, commission {r['commission']:,.2f}, fees {r['fees']:,.2f}"
              f"  = net {r['net_result']:,.2f}")
            w(f"    deposits {r['deposits']:,.2f}, withdrawals {r['withdrawals']:,.2f}, other {r['other']:,.2f}")
            for f in r["flags"]:
                w(f"    FLAG: {f}")
        t = res["totals"]
        w("")
        w(f"TOTAL ({t['accounts']} USD accounts, {t['not_read']} not read, {t['other_currency']} in another currency left out): start {t['opening_balance']:,.2f}, end {t['closing_balance']:,.2f}, "
          f"net result {t['net_result']:,.2f} (profit {t['gross_profit']:,.2f}, swap {t['swap']:,.2f}, commission {t['commission']:,.2f}, fees {t['fees']:,.2f}), "
          f"deposits {t['deposits']:,.2f}, withdrawals {t['withdrawals']:,.2f}")
