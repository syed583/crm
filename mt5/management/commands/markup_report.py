"""manage.py markup_report: a memo of the spread markup the MT5 group settings add, worked out from the settings and the deal counts. Reads only.

    manage.py markup_report --from 2026-09-01 --to 2026-12-12

Reads the groups' symbol settings and the symbols' specifications from the MT5 server (administrator connection, read calls only) and the deals of
the dates (the same read as the All MT5 accounts page). Nothing is written to MT5, to the database or to any file. No login, client name,
password or token is printed. The totals are labelled unverified: see mt5/markup_report.py.
"""

import calendar
from datetime import date, datetime, time, timezone

from django.core.management.base import BaseCommand, CommandError

from mt5 import markup_report as report
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.admin_service import get_admin_service


def _day(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise CommandError(f"'{text}' is not a date. Write it like 2026-12-12.") from None


class Command(BaseCommand):
    help = "Spread markup memo from the MT5 group settings (reads only; unverified)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="first", required=True, help="first day, YYYY-MM-DD (MT5 server clock)")
        parser.add_argument("--to", dest="last", required=True, help="last day, YYYY-MM-DD")

    def handle(self, *args, **o):
        from clients.views_staff import _mt5_users_rows          # the page's own list of accounts, groups and books (read only, kept for a few minutes)
        first, last = _day(o["first"]), _day(o["last"])
        if not first <= last or (last - first).days > 366:
            raise CommandError("--from must not be after --to, and the days must be 367 at most.")
        frm = calendar.timegm(datetime.combine(first, time.min, tzinfo=timezone.utc).utctimetuple())
        to = calendar.timegm(datetime.combine(last, time.max, tzinfo=timezone.utc).utctimetuple())
        try:
            rows = _mt5_users_rows()["rows"]
            with get_manager_service() as svc:
                deals = svc.deals_in_group("*", frm, to, strict=True)
            accounts = {r["login"]: {"group": r["group"], "book": r["book"], "currency": r["currency"], "kind": r["kind"]} for r in rows}
            wanted = {accounts[d.login]["group"] for d in deals if d.login in accounts and d.action in (0, 1)}
            with get_admin_service() as admin:
                if getattr(admin, "backend", "") != "live":
                    raise CommandError("This report reads the live MT5 server's settings; the test backend has none.")
                groups, symbols = report.read_groups(admin.api, wanted), report.read_symbols(admin.api)
        except ManagerServiceError as exc:
            raise CommandError(str(exc)) from None
        found = report.build(groups, symbols, deals, accounts, report.calibrate(groups, symbols))
        self.stdout.write(report.render(found, first, last))
