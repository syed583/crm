"""Check the "Balance on <day>" of the All MT5 accounts page against MT5's own end-of-day reports, read only.

The page works out a past balance as: the balance now minus every deal MT5 booked since. MT5 also keeps its own report of
each account at each day's close. This command puts the two side by side, account by account, and lists the accounts that
differ and the accounts that are no longer on the server (archived or deleted, so the page cannot see them). Nothing is
changed; logins and amounts only, no names or emails.

    manage.py check_opening_balance --date 2026-09-01
    manage.py check_opening_balance --date 2026-09-01 --type real_b --show 30
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError


def _ts(d: date, t: time) -> int:
    return calendar.timegm(datetime.combine(d, t, tzinfo=timezone.utc).utctimetuple())


class Command(BaseCommand):
    help = "Compare the page's balance at the start of a day with MT5's own daily reports, read only."

    def add_arguments(self, parser):
        parser.add_argument("--date", required=True, help="the day whose starting balance to check, YYYY-MM-DD (the page's 'Balance on' that day)")
        parser.add_argument("--type", action="append", default=[], help="real (default), real_a, real_b, real_mixed, real_unset or demo")
        parser.add_argument("--show", type=int, default=15, help="how many differing accounts to list")

    def handle(self, *args, **opts):
        from clients.views_staff import ACCOUNT_TYPES, MT5_USERS_CACHE_KEY, _mt5_users_rows
        from mt5.manager_service import ManagerServiceError, get_manager_service
        from mt5.period import changes_after

        try:
            day = date.fromisoformat(opts["date"])
        except ValueError:
            raise CommandError("--date must look like 2026-09-01")
        types = opts["type"] or ["real"]
        bad = [t for t in types if t not in ACCOUNT_TYPES]
        if bad:
            raise CommandError(f"Unknown type {bad}. Use: {', '.join(ACCOUNT_TYPES)}")
        prev = day - timedelta(days=1)
        w = self.stdout.write

        cache.delete(MT5_USERS_CACHE_KEY)
        try:
            data = _mt5_users_rows()
        except ManagerServiceError as exc:
            raise CommandError(f"MT5 could not be read: {exc}")
        until = data.get("server_now")
        day_end = datetime.combine(prev, time.max, tzinfo=timezone.utc)
        rows = [r for r in data["rows"] if any(ACCOUNT_TYPES[t][1](r) for t in types)]
        usd = [r for r in rows if r["currency"] == "USD"]
        later = [r for r in usd if r["registration"] and r["registration"] > day_end]
        counted = [r for r in usd if r not in later]

        after, err = changes_after(prev, until)
        if err:
            raise CommandError(f"MT5's deals could not be read: {err}")
        page = {r["login"]: round((r["balance"] or 0) - after.get(r["login"], {}).get("balance", 0.0), 2) for r in counted}

        try:
            with get_manager_service() as svc:
                reports = svc.daily_reports("*", _ts(prev, time.min), _ts(day, time.max))
        except ManagerServiceError as exc:
            raise CommandError(f"MT5's daily reports could not be read: {exc}")
        # MT5 may stamp the report of a day with that day or with the next one: try both, keep the one that agrees more often
        by_day: dict[date, dict[int, object]] = defaultdict(dict)
        for d in reports:
            stamp = datetime.fromtimestamp(d.time, tz=timezone.utc).date()
            old = by_day[stamp].get(d.login)
            if old is None or d.time > old.time:
                by_day[stamp][d.login] = d
        w(f"Start of {day:%d %b %Y} = close of {prev:%d %b %Y} (MT5 server clock). Types: {', '.join(types)}. USD accounts only.")
        w(f"MT5 daily reports read: {len(reports)} ({', '.join(f'{k:%d %b}: {len(v)}' for k, v in sorted(by_day.items())) or 'none'})")
        if not reports:
            w("MT5 returned no daily reports for these days, so only the page's own figure can be shown.")
        best, best_hits = None, -1
        for stamp in (prev, day):
            rep = by_day.get(stamp, {})
            hits = sum(1 for login, v in page.items() if login in rep and abs(rep[login].balance - v) <= 0.01)
            w(f"  reports stamped {stamp:%d %b}: {len(rep)} accounts, {hits} agree with the page")
            if hits > best_hits:
                best, best_hits = stamp, hits
        report = by_day.get(best, {}) if reports else {}

        page_total = round(sum(page.values()), 2)
        both = [l for l in page if l in report]
        diffs = sorted(((l, page[l], round(report[l].balance, 2)) for l in both if abs(report[l].balance - page[l]) > 0.01),
                       key=lambda x: -abs(x[2] - x[1]))
        w("")
        w(f"Accounts counted by the page: {len(page)} (left out as opened later: {len(later)})")
        w(f"Balance by the page (balance now minus deals since): {page_total:,.2f}")
        if report:
            rep_total = round(sum(report[l].balance for l in both), 2)
            w(f"Same accounts in MT5's report:                       {rep_total:,.2f}   difference {rep_total - round(sum(page[l] for l in both), 2):,.2f}")
            missing = [l for l in page if l not in report]
            if missing:
                w(f"Page accounts with no MT5 report that day: {len(missing)}, balance by the page {sum(page[l] for l in missing):,.2f}")
            gone = {l: v for l, v in report.items() if l not in {r['login'] for r in data['rows']}}
            if gone:
                w(f"Accounts in MT5's report that are no longer on the server (archived or deleted; the page cannot see them): "
                  f"{len(gone)}, balance {sum(v.balance for v in gone.values()):,.2f} (all currencies and types)")
            w(f"Accounts that differ: {len(diffs)} of {len(both)}")
            for l, mine, theirs in diffs[:opts["show"]]:
                w(f"  {l} | page {mine:,.2f} | MT5 report {theirs:,.2f} | difference {theirs - mine:,.2f}")
            if not diffs and not gone:
                w("Every account agrees with MT5's own report.")
        w(f"Read at server time {datetime.fromtimestamp(until, tz=timezone.utc):%d %b %Y %H:%M:%S}." if until else "")
        w("Nothing was changed.")
