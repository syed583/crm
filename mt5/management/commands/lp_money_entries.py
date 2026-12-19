"""manage.py lp_money_entries: every deposit, withdrawal, credit and charge of every LP coverage account, oldest first, with the balance after each one. Read only.

    manage.py lp_money_entries [--from 2026-07-01]

Use it to see where an opening balance comes from: the balance at the start of every month, and each non-trade entry with the balance right after it. Times are
the MT5 server's clock. Passwords are never printed. Nothing is written to MT5 or the CRM.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from mt5 import coverage


class Command(BaseCommand):
    help = "List the deposits, withdrawals and other non-trade entries of the LP coverage accounts with the balance after each (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", default="", help="only entries from this date on, YYYY-MM-DD (default: all)")

    def handle(self, *args, **opts):
        w = self.stdout.write
        start = (opts["start"] or "").strip()
        accounts, problems = coverage.configured()
        for p in problems:
            w(f"PROBLEM: {p}")
        if not accounts:
            raise CommandError("No complete COVERAGE_n block in .env.")
        names = {0: "buy", 1: "sell", 2: "balance", 3: "credit", 4: "charge", 5: "correction", 6: "bonus", 7: "commission", 20: "credit", 21: "credit"}
        path = coverage.terminal_path()
        for acct in sorted(accounts, key=lambda a: (a["name"].lower(), a["login"])):
            r = coverage.money_entries(acct, path=path)
            w("")
            w(f"[{r['n']}] {r['name']}  login {r['login']}  server {r['server']}")
            if not r["ok"]:
                w(f"    NOT READ: {r['error']}")
                continue
            w(f"    balance now {Decimal(r['balance']):,.2f} {r['currency']}; the deals add up to {Decimal(r['walk']):,.2f}"
              + ("" if r["balance"] == r["walk"] else f" (difference {Decimal(r['balance']) - Decimal(r['walk']):,.2f}: MT5 did not give the whole history)"))
            w("    balance at the start of each month with deals: " + ", ".join(f"{m['month']} {Decimal(m['balance']):,.2f}" for m in r["months"]))
            rows = [e for e in r["entries"] if not start or e["time"][:10] >= start]
            w(f"    {len(rows)} non-trade entr{'y' if len(rows) == 1 else 'ies'}{' from ' + start if start else ''}:")
            for e in rows:
                kind = names.get(e["type"], f"type {e['type']}")
                w(f"      {e['time']}  {kind:<10} {Decimal(e['amount']):>14,.2f}   balance after {Decimal(e['after']):>14,.2f}" + (f"   {e['comment']}" if e["comment"] else ""))
