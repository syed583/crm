"""manage.py check_coverage_history --from 2026-09-01: is the balance at the start of the LP page right for every coverage account? Read only.

    manage.py check_coverage_history --from 2026-09-01

For each account in .env: when its first deal was, whether MT5 gave the WHOLE history (the deals must add up to the balance now), the balance at the end of the day
before the start date and of the first days after it, and the trades closed before the start date and the ones closed after it but opened before it (the "old
trades"). Times are the MT5 server's clock. Passwords are never printed. Nothing is written to MT5 or the CRM.
"""

from datetime import date

from django.core.management.base import BaseCommand, CommandError

from mt5 import coverage


class Command(BaseCommand):
    help = "Check the opening balance of the LP coverage accounts against their whole deal history (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", required=True, help="the start date, YYYY-MM-DD (for example 2026-09-01)")
        parser.add_argument("--days", type=int, default=3, help="how many days from the start date to show the closing balance of (default 3)")

    def handle(self, *args, **opts):
        try:
            start = date.fromisoformat(opts["start"])
        except ValueError:
            raise CommandError("The date is YYYY-MM-DD.") from None
        w = self.stdout.write
        accounts, problems = coverage.configured()
        for p in problems:
            w(f"PROBLEM: {p}")
        if not accounts:
            raise CommandError("No complete COVERAGE_n block in .env.")
        w(f"Opening balance check for {start} (MT5 server clock). Read only.")
        path = coverage.terminal_path()
        for acct in sorted(accounts, key=lambda a: (a["name"].lower(), a["login"])):
            r = coverage.history_check(acct, start, days=opts["days"], path=path)
            w("")
            w(f"[{r['n']}] {r['name']}  login {r['login']}  server {r['server']}")
            if not r["ok"]:
                w(f"    NOT READ: {r['error']}")
                continue
            w(f"    {r['deals']} deals in the history ({r['trades']} buy/sell), first deal {r['first_deal'] or 'none'}"
              + (f", first deposit/withdrawal {r['first_money']['time']} ({r['first_money']['amount']:,.2f})" if r["first_money"] else ""))
            if r["complete"]:
                w("    history complete: yes (the deals add up to the balance now)")
            else:
                w(f"    history complete: NO. The balance now is {r['balance']:,.2f} but the deals add up to {r['walk']:,.2f} (difference {r['gap']:,.2f}). "
                  "MT5 did not give the whole history, so a balance at the start worked out from it can be wrong for this account.")
            if r["subcent"]:
                w(f"    {r['subcent']} deals carry a fraction of a cent. MT5 books every deal in cents: each deal in cents leaves {r['gap']:,.2f} to the balance now "
                  f"(the deals added with their fractions would leave {r['gap_exact']:,.2f}).")
            w(f"    balance at the start of {start} (= end of the day before): {r['balance_before']:,.2f} {r['currency']}")
            for e in r["day_ends"]:
                w(f"    balance at the end of {e['day']}: {e['balance']:,.2f}")
            b, c = r["before"], r["carried"]
            w(f"    trades closed before {start}: {b['trades']} ({b['volume']:.2f} lots), profit {b['profit']:,.2f}, swap {b['swap']:,.2f}, commission {b['commission']:,.2f}")
            w(f"    trades closed from {start} on that were opened before it (old trades): {c['trades']} ({c['volume']:.2f} lots), profit {c['profit']:,.2f}, swap {c['swap']:,.2f}, commission {c['commission']:,.2f}")
