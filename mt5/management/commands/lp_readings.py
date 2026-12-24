"""manage.py lp_readings --at "2026-12-23 00:00" [--utc-offset 5.5]: what the saved readings say about every LP coverage account around one moment. Read only.

The LP page shows a past day's equity as the last reading before that server's midnight. A team sheet is usually taken at one fixed moment, so the two can
differ for accounts with open trades. This prints, for the moment you give, the saved reading just before and just after it (time, balance, credit,
floating P/L, equity), so you can see which figure the sheet matches. It reads files only: it does not connect to MT5 and writes nothing.

    manage.py lp_readings --at "2026-12-23 00:00"                      the time is UTC
    manage.py lp_readings --at "2026-12-23 05:30" --utc-offset 5.5     the time is India time (UTC+5:30)

To find the moment a sheet was taken, give its equity per LP: the command tries every 10 minutes from --at for 24 hours and prints the five moments
whose readings are closest to the sheet:

    manage.py lp_readings --at "2026-12-23 00:00" --match "LUNARO=520862,VOG=242553,MP=194296,SCOPE=78408,SGFX=18239"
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
        parser.add_argument("--match", default="", help='find the moment a sheet was taken: "LUNARO=520862,VOG=242553,MP=194296,SCOPE=78408" (equity per LP)')
        parser.add_argument("--hours", type=int, default=24, help="with --match: how many hours after --at to look (default 24)")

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
        if opts["match"]:
            return self.find_moment(named, at, opts["match"], opts["hours"])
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

    ALIASES = {"MP": "MONEYPLANTFX", "MONEYPLANT": "MONEYPLANTFX"}

    def find_moment(self, named, at, text, hours):
        w = self.stdout.write
        targets = {}
        try:
            for part in text.split(","):
                lp, value = part.split("=")
                lp = lp.strip().upper()
                targets[self.ALIASES.get(lp, lp)] = float(value.replace(" ", "").replace("_", ""))
        except ValueError:
            raise CommandError('--match must look like "LUNARO=520862,VOG=242553"')
        end = at + timedelta(hours=hours)
        series = {}
        for name, login in named:
            lp = name.split()[0].upper()
            if lp in targets:
                series.setdefault(lp, []).append(coverage_eod.readings_between(login, at - timedelta(minutes=10), end + timedelta(minutes=10)))
        missing = [lp for lp in targets if lp not in series or not all(series[lp])]
        if missing:
            w("No saved readings in that window for: " + ", ".join(missing))
            return
        scored = []
        slot = at
        while slot <= end:
            totals, ok = {}, True
            for lp, accounts in series.items():
                total = 0.0
                for readings in accounts:
                    near = min(readings, key=lambda r: abs((r["at"] - slot).total_seconds()))
                    if abs((near["at"] - slot).total_seconds()) > 420 or near["equity"] is None:
                        ok = False
                        break
                    total += near["equity"]
                if not ok:
                    break
                totals[lp] = total
            if ok:
                scored.append((sum(abs(totals[lp] - targets[lp]) for lp in targets), slot, totals))
            slot += timedelta(minutes=10)
        if not scored:
            w("No moment in that window has a reading for every account asked for.")
            return
        w(f"Moments closest to the sheet (equity per LP, raw MT5 readings; the sheet's figure in brackets). Window {at:%d %b %H:%M} to {end:%d %b %H:%M} UTC:")
        for score, slot, totals in sorted(scored, key=lambda x: x[0])[:5]:
            w(f"  {slot:%d %b %H:%M} UTC  total gap {score:,.2f}")
            for lp in targets:
                w(f"      {lp}: {totals[lp]:,.2f} ({targets[lp]:,.2f})  gap {totals[lp] - targets[lp]:+,.2f}")
