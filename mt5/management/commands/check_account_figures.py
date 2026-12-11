"""Check the figures of the All MT5 accounts page against MT5 itself, read only.

For the same choice as the page (account types, one group, dates) it prints, per MT5 group: the book, the number of accounts,
balance, equity, credit and floating P/L now, and for the dates the closed P/L, deposits and withdrawals. Each figure is
worked out twice: the way the page does it, and again straight from MT5 account by account. "same" means both agree;
the per-group numbers can then be compared with MT5 Manager. Nothing is written anywhere; no names or emails are printed.

    manage.py check_account_figures --type real_a
    manage.py check_account_figures --type real_a --type real_b --from 2026-11-01 --to 2026-12-09
    manage.py check_account_figures --group "real\\MX\\MX-A\\MX-STD-NETT-USD-A"
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timezone

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Compare the All MT5 accounts figures with MT5, read only."

    def add_arguments(self, parser):
        parser.add_argument("--type", action="append", default=[], help="real, real_a, real_b, real_mixed, real_unset or demo (repeat for several)")
        parser.add_argument("--group", default="", help="one MT5 group name")
        parser.add_argument("--from", dest="start", default="", help="first day, YYYY-MM-DD")
        parser.add_argument("--to", dest="end", default="", help="last day, YYYY-MM-DD")

    def handle(self, *args, **opts):
        from clients.views_staff import ACCOUNT_TYPES, MT5_USERS_CACHE_KEY, _mt5_users_rows
        from mt5.manager_service import get_manager_service
        from mt5.period import blank, figures

        bad = [t for t in opts["type"] if t not in ACCOUNT_TYPES]
        if bad:
            raise CommandError(f"Unknown type {bad}. Use: {', '.join(ACCOUNT_TYPES)}")
        try:
            start = date.fromisoformat(opts["start"]) if opts["start"] else None
            end = date.fromisoformat(opts["end"]) if opts["end"] else None
        except ValueError:
            raise CommandError("Dates are YYYY-MM-DD.")
        if (start or end) and not (start and end):
            raise CommandError("Give both --from and --to.")

        cache.delete(MT5_USERS_CACHE_KEY)                     # read MT5 now, not the one-minute copy
        rows = _mt5_users_rows()["rows"]
        if opts["type"]:
            rows = [r for r in rows if any(ACCOUNT_TYPES[t][1](r) for t in opts["type"])]
        if opts["group"]:
            rows = [r for r in rows if r["group"] == opts["group"]]
        with_demo = "demo" in opts["type"]
        counted = [r for r in rows if r["currency"] == "USD" and (with_demo or r["kind"] != "demo")]
        self.stdout.write(f"Accounts chosen: {len(rows)} ({len(counted)} in USD and added up; {len(rows) - len(counted)} in other currencies or demo left out)")

        period = {}
        if start:
            cache.delete(f"mt5.period.{start.isoformat()}.{end.isoformat()}")
            period, error = figures(start, end)
            if error:
                raise CommandError(f"MT5 could not be read: {error}")

        # the same figures again, straight from MT5, one account at a time
        direct, direct_period = {}, {}
        frm = calendar.timegm(datetime.combine(start, time.min, tzinfo=timezone.utc).utctimetuple()) if start else 0
        to = calendar.timegm(datetime.combine(end, time.max, tzinfo=timezone.utc).utctimetuple()) if start else 0
        with get_manager_service() as svc:
            for r in counted:
                st = svc.account_state(r["login"])
                direct[r["login"]] = (st.balance, st.equity, st.credit, st.profit)
                if start:
                    p = blank()
                    for d in svc.deals(r["login"], frm, to):
                        if d.action in (0, 1):
                            p["pl"] += d.profit + d.swap + d.commission + d.fee
                        elif d.action == 2:
                            p["deposits" if d.profit >= 0 else "withdrawals"] += abs(d.profit)
                    direct_period[r["login"]] = p

        groups = defaultdict(lambda: defaultdict(float))
        for r in counted:
            g = groups[r["group"]]
            g["book"] = r["book"] or "not set"
            g["accounts"] += 1
            for k, v in zip(("balance", "equity", "credit", "floating"), (r["balance"] or 0, r["equity"] or 0, r["credit"] or 0, r.get("profit") or 0)):
                g[k] += v
            for k, v in zip(("d_balance", "d_equity", "d_credit", "d_floating"), direct[r["login"]]):
                g[k] += v
            if start:
                p, q = period.get(r["login"], blank()), direct_period[r["login"]]
                for k in ("pl", "deposits", "withdrawals"):
                    g[k] += p[k]; g["d_" + k] += q[k]

        cols = ["balance", "equity", "credit", "floating"] + (["pl", "deposits", "withdrawals"] if start else [])
        self.stdout.write("")
        self.stdout.write("group | book | accounts | " + " | ".join(cols))
        totals = defaultdict(float)
        for name in sorted(groups):
            g = groups[name]
            self.stdout.write(f"{name} | {g['book']} | {int(g['accounts'])} | " + " | ".join(f"{g[c]:,.2f}" for c in cols))
            for c in cols:
                totals[c] += g[c]; totals["d_" + c] += g["d_" + c]
        self.stdout.write("")
        label = {"balance": "Balance", "equity": "Equity", "credit": "Credit", "floating": "Floating P/L", "pl": "Closed P/L in period",
                 "deposits": "Deposits in period", "withdrawals": "Withdrawals in period"}
        for c in cols:
            page, mt5 = round(totals[c], 2), round(totals["d_" + c], 2)
            self.stdout.write(f"{label[c]}: page {page:,.2f} | MT5 account by account {mt5:,.2f} | {'same' if abs(page - mt5) < 0.01 else 'DIFFERENT'}")
        self.stdout.write("Nothing was changed.")
