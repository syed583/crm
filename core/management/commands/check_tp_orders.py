"""manage.py check_tp_orders: the TP deals grouped by client order against MT5's own deals, and the slippage per order. Reads only.

    manage.py check_tp_orders --from 2026-09-01 --to 2026-12-12            [--order 900803]

Reads the TP's GetDeals and GetDealsData and MT5's own deals (the same read as the All MT5 accounts page). Nothing is written to the TP, MT5, the database or
a file; no login, client name, password or token is printed. The numbers are labelled pending Tools for Brokers confirmation. See portal/tp_orders.py.
"""

import calendar
from datetime import date, datetime, time, timedelta, timezone

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from mt5.manager_service import ManagerServiceError, get_manager_service
from portal import tp_api, tp_orders
from portal.bridge import BridgeError


def _day(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise CommandError(f"'{text}' is not a date. Write it like 2026-12-12.") from None


class Command(BaseCommand):
    help = "TP deals by client order against MT5, and slippage per order (reads only; pending Tools for Brokers confirmation)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="first", required=True, help="first day, YYYY-MM-DD")
        parser.add_argument("--to", dest="last", required=True, help="last day, YYYY-MM-DD")
        parser.add_argument("--order", default="900803", help="an MT5 order number to show in full")
        parser.add_argument("--platform", default="", help="default TP_PLATFORM_NAME")

    def handle(self, *args, **o):
        first, last = _day(o["first"]), _day(o["last"])
        if not first <= last or (last - first).days > 119:
            raise CommandError("--from must not be after --to, and the days must be 120 at most.")
        platform = o["platform"] or settings.TP_PLATFORM_NAME
        if not platform:
            raise CommandError("Say which platform: --platform \"MT5 Live\", or set TP_PLATFORM_NAME in .env.")
        start, end = datetime(first.year, first.month, first.day), datetime(last.year, last.month, last.day) + timedelta(days=1)
        frm = calendar.timegm(datetime.combine(first, time.min, tzinfo=timezone.utc).utctimetuple())
        to = calendar.timegm(datetime.combine(last, time.max, tzinfo=timezone.utc).utctimetuple())
        try:
            tp_rows = tp_api.in_days(lambda a, b: tp_api.deals(platform, a, b), start, end)
            mt5_rows = tp_api.in_days(lambda a, b: tp_api.mt5_deals(platform, a, b), start, end)
        except BridgeError as exc:
            raise CommandError(str(exc)) from None
        try:
            with get_manager_service() as svc:
                deals = svc.deals_in_group("*", frm, to, strict=True)
        except ManagerServiceError as exc:
            raise CommandError(str(exc)) from None
        mt5_deals = {d.ticket: {"lots": d.volume_lots, "price": d.price, "digits": d.digits} for d in deals if d.action in (0, 1)}
        self.stdout.write(tp_orders.render(tp_orders.analyse(tp_rows, mt5_rows, mt5_deals, o["order"]), first, last))
