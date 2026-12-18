"""manage.py check_coverage_accounts: log in to every LP coverage account listed in .env with its investor password and show what MT5 says. Read only.

    manage.py check_coverage_accounts --from 2026-12-14 --to 2026-12-16

For each account: did the login work, is it the account and server that .env says, is it really a read-only (investor) login, balance, equity,
floating P/L, open positions, and for the days the trade profit, swap, commission and fees. Passwords are never printed.
"""

from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from mt5 import coverage


class Command(BaseCommand):
    help = "Check the LP coverage accounts of .env against MT5 (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", default="", help="first day, YYYY-MM-DD (default: 7 days ago)")
        parser.add_argument("--to", dest="end", default="", help="last day, YYYY-MM-DD (default: today)")

    def handle(self, *args, **opts):
        try:
            end = date.fromisoformat(opts["end"]) if opts["end"] else timezone.localdate()
            start = date.fromisoformat(opts["start"]) if opts["start"] else end - timedelta(days=7)
        except ValueError:
            raise CommandError("Dates are YYYY-MM-DD.") from None
        w = self.stdout.write
        accounts, problems = coverage.configured()
        w(f"Coverage accounts in .env: {len(accounts)}.  Terminal: {coverage.terminal_path() or 'not set (the default MT5 terminal is used)'}")
        for p in problems:
            w(f"  PROBLEM: {p}")
        if not accounts:
            raise CommandError("No complete COVERAGE_n block in .env.")
        rows, _ = coverage.read_all(start, end)
        w(f"Days {start} to {end} (MT5 server clock). Read only.")
        good = 0
        for r in rows:
            w("")
            w(f"[{r['n']}] {r['name']}  login {r['login']}  server {r['server']}")
            if not r["ok"]:
                w(f"    NOT READ: {r['error']}")
                continue
            notes = []
            if r["logged_in"] != r["login"]:
                notes.append(f"MISMATCH: MT5 logged in as {r['logged_in']}, .env says {r['login']}")
            if r["server_name"].strip().lower() != r["server"].strip().lower():
                notes.append(f"server name differs: MT5 says '{r['server_name']}', .env says '{r['server']}'")
            if not r["investor"]:
                notes.append("WARNING: this login is allowed to trade. It is not an investor login. Put the INVESTOR password in .env, not the master password")
            good += 0 if notes and any(n.startswith("MISMATCH") for n in notes) else 1
            w(f"    OK, {r['currency']}: balance {r['balance']:,.2f}  equity {r['equity']:,.2f}  floating {r['floating']:,.2f}  credit {r['credit']:,.2f}  read-only login: {'yes' if r['investor'] else 'NO'}")
            if r.get("opening_set"):
                o = r["opening_set"]
                w(f"    opening set in .env: {o['amount']:,.2f} on {o['day']}" + (f"; {r['excluded']:,.2f} before it is not counted" if o["applied"] else " (not applied: these days start before it)"))
            p = r["positions"]
            w(f"    open positions {p['count']} ({p['lots']} lots): floating profit {p['profit']:,.2f}, swap so far {p['swap']:,.2f}")
            w(f"    balance at the start of the days {r['opening_balance']:,.2f}, at the end {r['closing_balance']:,.2f} (worked out from the balance now and the deals); server clock: "
              + (f"UTC{r['server_utc_offset']:+d} ({r['server_utc_offset_from']})" if r["server_utc_offset"] is not None else "UTC offset unknown (set COVERAGE_%d_SERVER_UTC_OFFSET in .env)" % r["n"]))
            t, m = r["trade"], r["money"]
            w(f"    closed in the days: {t['deals']} deals, {t['lots']:.2f} lots, profit {t['profit']:,.2f}, swap {t['swap']:,.2f}, commission {t['commission']:,.2f}, fees {t['fee']:,.2f}")
            w(f"    money: deposits {m['deposits']:,.2f}, withdrawals {m['withdrawals']:,.2f}, credit {m['credit']:,.2f}, other {m['other']:,.2f}")
            for n in notes:
                w(f"    {n}")
        w("")
        w(f"{good} of {len(accounts)} accounts read and matched. Send this whole output back.")
