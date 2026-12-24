"""The client side of the A-book sheet for a past day, from MT5's own daily reports (read only). Prints the per-LP credit, equity and client balance for both ways
MT5 can stamp a day's report (with that day or with the next one), so the one that agrees with the team's sheet can be told. Nothing is changed; no names or emails.

    manage.py abook_daily --day 2026-12-23
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from django.core.management.base import BaseCommand, CommandError


def _ts(d: date, t: time) -> int:
    return calendar.timegm(datetime.combine(d, t, tzinfo=timezone.utc).utctimetuple())


class Command(BaseCommand):
    help = "The A-book sheet's client side for a past day from MT5's daily reports, read only."

    def add_arguments(self, parser):
        parser.add_argument("--day", required=True, help="the server day whose close to read, YYYY-MM-DD")
        parser.add_argument("--logins", action="store_true", help="also list every real login that held credit at that close: login, group, book, credit, equity (no names)")
        parser.add_argument("--back", type=int, default=60, help="how many days before it to look for an account's last report (default 60)")

    def handle(self, *args, **opts):
        from clients.views_staff import _mt5_users_rows
        from django.core.cache import cache
        from clients.views_staff import MT5_USERS_CACHE_KEY
        from mt5 import abook_sheet
        from mt5.manager_service import ManagerServiceError, get_manager_service
        try:
            day = date.fromisoformat(opts["day"])
        except ValueError:
            raise CommandError("--day must look like 2026-12-23") from None
        w = self.stdout.write
        cache.delete(MT5_USERS_CACHE_KEY)
        try:
            users = _mt5_users_rows()["rows"]
            with get_manager_service() as svc:
                reports = svc.daily_reports("*", _ts(day - timedelta(days=opts["back"]), time.min), _ts(day + timedelta(days=1), time.max))
        except ManagerServiceError as exc:
            raise CommandError(f"MT5 could not be read: {exc}") from None
        stamps = defaultdict(int)
        for d in reports:
            stamps[datetime.fromtimestamp(d.time, tz=timezone.utc).date()] += 1
        w(f"MT5 daily reports read: {len(reports)} over {len(stamps)} days (last stamped {max(stamps):%d %b}, {stamps[max(stamps)]} logins)." if stamps else "MT5 returned no daily reports.")
        latest = abook_sheet.latest_reports(reports, day)
        on_day = sum(1 for d in latest.values() if datetime.fromtimestamp(d.time, tz=timezone.utc).date() == day)
        lines, other = abook_sheet.from_daily_reports(reports, users, day)
        w("")
        w(f"Close of {day:%d %b %Y}: {len(latest)} logins have a report up to that day ({on_day} stamped that day, {len(latest) - on_day} carried from an earlier day).")
        for label, v in lines.items():
            w(f"  {label:<10} credit {v['credit']:>14,.2f}  equity {v['equity']:>14,.2f}  client balance {v['balance']:>12,.2f}  accounts {v['accounts']}")
        w(f"  other A-book groups: {other['accounts']} accounts, credit {other['credit']:,.2f}, equity {other['equity']:,.2f}")
        w(f"  TOTAL      credit {sum(v['credit'] for v in lines.values()):>14,.2f}  equity {sum(v['equity'] for v in lines.values()):>14,.2f}"
          f"  client balance {sum(v['balance'] for v in lines.values()):>12,.2f}")
        from clients.views_staff import _is_real
        left = abook_sheet.excluded_logins(abook_sheet._groups())
        none = [u for u in users if _is_real(u) and u["status"] == "active" and u["currency"] == "USD" and u["login"] not in latest and u["book"] in ("A", "mixed") and u["login"] not in left]
        w(f"Left out on purpose (the sheet does not count them): logins {', '.join(str(x) for x in sorted(left)) or 'none'}.")
        w("")
        w(f"A-book/mixed real logins with no report in these {opts['back']} days: {len(none)} (their credit now {sum(u['credit'] or 0 for u in none):,.2f}, equity now {sum(u['equity'] or 0 for u in none):,.2f}); they are not in the lines above.")
        if opts["logins"]:
            from clients.views_staff import _is_real
            mine = {u["login"]: u for u in users if _is_real(u) and u["status"] == "active" and u["currency"] == "USD"}
            w("")
            w("Real USD logins with credit at that close (login | group | book | credit | equity | report):")
            rows = []
            for login, d in latest.items():
                if login in mine and abs(d.credit) > 0.005:
                    rows.append((login, mine[login]["group"], mine[login]["book"] or "-", d.credit, d.equity, "day" if datetime.fromtimestamp(d.time, tz=timezone.utc).date() == day else "older"))
            for login in mine:
                if login not in latest and abs(mine[login]["credit"] or 0) > 0.005:
                    rows.append((login, mine[login]["group"], mine[login]["book"] or "-", mine[login]["credit"], mine[login]["equity"], "NO REPORT (values now)"))
            for r in sorted(rows, key=lambda x: (x[1], -x[3])):
                w(f"  {r[0]} | {r[1]} | {r[2]} | {r[3]:,.2f} | {r[4]:,.2f} | {r[5]}")
        w("Nothing was changed.")
