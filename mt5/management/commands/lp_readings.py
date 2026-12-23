"""manage.py lp_readings --at "2026-12-23 00:00" [--utc-offset 5.5]: what the saved readings say about every LP coverage account around one moment. Read only.

The LP page shows a past day's equity as the last reading before that server's midnight. A team sheet is usually taken at one fixed moment, so the two can
differ for accounts with open trades. This prints, for the moment you give, the saved reading just before and just after it (time, balance, credit,
floating P/L, equity), so you can see which figure the sheet matches. It reads files only: it does not connect to MT5 and writes nothing.

    manage.py lp_readings --at "2026-12-23 00:00"                      the time is UTC
    manage.py lp_readings --at "2026-12-23 05:30" --utc-offset 5.5     the time is India time (UTC+5:30)
"""

from datetime import datetime, timedelta, timezone

from django.core.management.base import BaseCommand, CommandError

from mt5 import coverage, coverage_eod


def _n(v):
    return "-" if v is None else f"{v:,.2f}"


def _line(label, r, at):
    if not r:
        return f"    {label}: no saved reading"
    gap = int(abs((r["at"] - at).total_seconds()) // 60)
    return (f"    {label}: {r['at']:%d %b %H:%M} UTC ({gap} min away)  balance {_n(r['balance'])}  credit {_n(r['credit'])}  "
            f"floating {_n(r['floating'])}  equity {_n(r['equity'])}")


class Command(BaseCommand):
    help = "Saved readings of the LP coverage accounts around one moment (reads files only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--at", required=True, help='the moment, "YYYY-MM-DD HH:MM" (UTC unless --utc-offset is given)')
        parser.add_argument("--utc-offset", type=float, default=0.0, help="hours your time is ahead of UTC, e.g. 5.5 for India (default 0 = UTC)")

    def handle(self, *args, **opts):
        w = self.stdout.write
        try:
            local = datetime.strptime(opts["at"].strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            raise CommandError('--at must look like "2026-12-23 00:00"')
        at = local.replace(tzinfo=timezone.utc) - timedelta(hours=opts["utc_offset"])
        accounts, _problems = coverage.configured()
        named = [(a["name"], a["login"]) for a in accounts]
        if not named:                                  # no .env here: use the accounts that have saved readings
            folder = coverage_eod.store() / "snap"
            named = [(f"login {p.name}", int(p.name)) for p in sorted(folder.iterdir()) if p.is_dir() and p.name.isdigit()] if folder.is_dir() else []
        if not named:
            w("No coverage accounts and no saved readings found.")
            return
        w(f"Saved readings around {at:%d %b %Y %H:%M} UTC (read only; nothing is read from MT5):")
        sums = {}
        for name, login in named:
            near = coverage_eod.readings_near(login, at)
            w(f"  {name} ({login})")
            w(_line("just before", near["before"], at))
            w(_line("just after ", near["after"], at))
            pick = near["before"] or near["after"]
            if pick and pick["equity"] is not None:
                lp = name.split()[0].upper()
                s = sums.setdefault(lp, {"equity": 0.0, "credit": 0.0})
                s["equity"] += pick["equity"]
                s["credit"] += pick["credit"] or 0.0
        w("Per LP, using the reading just before the moment (or the first after it when none is before):")
        for lp, s in sums.items():
            w(f"  {lp}: equity {_n(s['equity'])}  credit {_n(s['credit'])}")
