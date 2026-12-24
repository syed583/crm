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
                reports = svc.daily_reports("*", _ts(day - timedelta(days=1), time.min), _ts(day + timedelta(days=1), time.max))
        except ManagerServiceError as exc:
            raise CommandError(f"MT5 could not be read: {exc}") from None
        by_stamp: dict[date, dict[int, object]] = defaultdict(dict)
        for d in reports:
            stamp = datetime.fromtimestamp(d.time, tz=timezone.utc).date()
            old = by_stamp[stamp].get(d.login)
            if old is None or d.time > old.time:
                by_stamp[stamp][d.login] = d
        w(f"MT5 daily reports read: {len(reports)} ({', '.join(f'stamped {k:%d %b}: {len(v)}' for k, v in sorted(by_stamp.items())) or 'none'}).")
        for stamp in (day, day + timedelta(days=1)):
            rep = list(by_stamp.get(stamp, {}).values())
            w("")
            w(f"Reports stamped {stamp:%d %b %Y} ({len(rep)} logins):")
            if not rep:
                w("  none")
                continue
            lines, other = abook_sheet.from_daily_reports(rep, users)
            for label, v in lines.items():
                w(f"  {label:<10} credit {v['credit']:>14,.2f}  equity {v['equity']:>14,.2f}  client balance {v['balance']:>12,.2f}  accounts {v['accounts']}")
            w(f"  other A-book groups: {other['accounts']} accounts, credit {other['credit']:,.2f}, equity {other['equity']:,.2f}")
            w(f"  TOTAL      credit {sum(v['credit'] for v in lines.values()):>14,.2f}  equity {sum(v['equity'] for v in lines.values()):>14,.2f}"
              f"  client balance {sum(v['balance'] for v in lines.values()):>12,.2f}")
        w("")
        w("Nothing was changed.")
