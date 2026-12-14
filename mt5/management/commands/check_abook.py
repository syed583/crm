"""manage.py check_abook: which mark on MT5's deals shows that a trade went to the liquidity provider. Reads only.

For each book of Group mapping it prints the lots traded, and how many of them carry a provider price, a gateway name and a provider ticket. The
mark that really means A-book should be on next to none of the B-book lots and on nearly all of the A-book lots.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from mt5.manager_service import ManagerServiceError, get_manager_service

BOOKS = (("A", "A-book groups"), ("B", "B-book groups"), ("mixed", "Mixed groups"), ("", "Book not set"))


class Command(BaseCommand):
    help = "Show which mark on MT5's deals tells A-book from B-book (reads only)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30, help="how many days back, up to 366 (default 30)")

    def handle(self, *args, **options):
        from clients.views_staff import _is_real, _mt5_users_rows
        from portal.tradecosts import _ts
        end = timezone.localdate()
        start = end - timedelta(days=min(max(options["days"], 1), 366) - 1)
        try:
            real = {r["login"]: r["book"] for r in _mt5_users_rows()["rows"] if _is_real(r)}
            with get_manager_service() as svc:
                deals = svc.deals_in_group("*", _ts(start, time.min), _ts(end, time.max), strict=True)
        except ManagerServiceError as exc:
            raise CommandError(f"Could not read MT5: {exc}") from None
        table = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])       # book: lots, with a price, with a gateway name, with a provider ticket
        names, odd = defaultdict(float), defaultdict(float)
        for d in deals:
            if d.login not in real or d.action not in (0, 1):
                continue
            row = table[real[d.login] if real[d.login] in dict(BOOKS) else ""]
            row[0] += d.volume_lots
            if d.price_gateway > 0:
                row[1] += d.volume_lots
                if real[d.login] == "B":
                    odd[d.login] += d.volume_lots
            if d.gateway:
                row[2] += d.volume_lots
                names[d.gateway] += d.volume_lots
            if d.external_id:
                row[3] += d.volume_lots
        out = self.stdout.write
        out(f"Real accounts, {start:%d %b %Y} to {end:%d %b %Y}. Lots of buy and sell deals.")
        out(f"{'':16}{'lots':>12}{'LP price':>12}{'gateway':>12}{'LP ticket':>12}")
        for key, label in BOOKS:
            out(f"{label:16}" + "".join(f"{v:12.2f}" for v in table[key]))
        out("Gateway names: " + (", ".join(f"{n} ({v:.2f} lots)" for n, v in sorted(names.items(), key=lambda x: -x[1])[:10]) or "none"))
        out("B-book accounts with an LP price: " + (", ".join(f"{login} ({v:.2f})" for login, v in sorted(odd.items(), key=lambda x: -x[1])[:8]) or "none"))
