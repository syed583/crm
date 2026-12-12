"""Check the balance bridge of the All MT5 accounts page against MT5's own deals, read only.

The page shows: balance at the start + deposits - withdrawals + trading result + Other = balance at the end. The start and end balances
come from today's balance minus the deals booked after; "Other" is what is left over. This command counts "Other" a second way, straight
from the deals (charges, corrections, bonus, commissions, taxes ...), and says whether the two agree. A difference means something is
missing from the picture: say which accounts. Nothing is changed; logins and amounts only, no names.

    manage.py check_balance_bridge --from 2026-09-01 --to 2026-12-12
    manage.py check_balance_bridge --from 2026-09-01 --to 2026-12-12 --type real
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError

ACTIONS = {0: "Buy", 1: "Sell", 2: "Balance (deposit / withdrawal)", 3: "Credit", 4: "Charge", 5: "Correction", 6: "Bonus", 7: "Commission",
           8: "Daily commission", 9: "Monthly commission", 10: "Agent daily", 11: "Agent monthly", 12: "Interest", 13: "Buy cancelled",
           14: "Sell cancelled", 15: "Dividend", 16: "Dividend franked", 17: "Tax", 18: "Agent", 19: "Stop-out compensation",
           20: "Stop-out compensation (credit)"}
NOT_OTHER = (0, 1, 2, 3, 20)                 # trades, deposits and withdrawals, and credit: each has its own line on the page


def _ts(d: date, t: time) -> int:
    return calendar.timegm(datetime.combine(d, t, tzinfo=timezone.utc).utctimetuple())


class Command(BaseCommand):
    help = "Check the page's balance bridge (start + deposits - withdrawals + trading + other = end) against MT5's deals, read only."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", required=True, help="first day, YYYY-MM-DD")
        parser.add_argument("--to", dest="end", required=True, help="last day, YYYY-MM-DD")
        parser.add_argument("--type", action="append", default=[], help="account type like the page (real, real_a, real_b, demo ...); default all")
        parser.add_argument("--show", type=int, default=15, help="how many accounts with a difference to list")

    def handle(self, *args, **opts):
        from clients.views_staff import ACCOUNT_TYPES, MT5_USERS_CACHE_KEY, _mt5_users_rows
        from mt5.manager_service import ManagerServiceError, get_manager_service
        from mt5.period import changes_after, figures

        try:
            start, end = date.fromisoformat(opts["start"]), date.fromisoformat(opts["end"])
        except ValueError:
            raise CommandError("--from and --to must look like 2026-09-01")
        if start > end:
            start, end = end, start
        types = opts["type"]
        bad = [t for t in types if t not in ACCOUNT_TYPES]
        if bad:
            raise CommandError(f"Unknown type {bad}. Use: {', '.join(ACCOUNT_TYPES)}")
        w = self.stdout.write

        cache.delete(MT5_USERS_CACHE_KEY)
        try:
            data = _mt5_users_rows()
        except ManagerServiceError as exc:
            raise CommandError(f"MT5 could not be read: {exc}")
        until = data.get("server_now")
        with_demo = "demo" in types
        day_start, day_end = datetime.combine(start, time.min, tzinfo=timezone.utc), datetime.combine(end, time.max, tzinfo=timezone.utc)
        rows = [r for r in data["rows"] if (not types or any(ACCOUNT_TYPES[t][1](r) for t in types))
                and r["currency"] == "USD" and (with_demo or r["kind"] != "demo") and not (r["registration"] and r["registration"] > day_end)]
        logins = {r["login"] for r in rows}

        frm, to = _ts(start, time.min), _ts(end, time.max)
        if until is not None and until < to:
            to = until
        try:
            with get_manager_service() as svc:
                deals = svc.deals_in_group("*", frm, to, strict=True)
        except ManagerServiceError as exc:
            raise CommandError(f"MT5's deals could not be read: {exc}")
        by_action: dict[int, list] = defaultdict(lambda: [0, 0.0])
        explained: dict[int, float] = defaultdict(float)
        for d in deals:
            if d.login not in logins or d.time > to:
                continue
            amount = d.profit if d.action in (3, 20) else d.profit + d.swap + d.commission + d.fee
            by_action[d.action][0] += 1
            by_action[d.action][1] += amount
            if d.action not in NOT_OTHER:
                explained[d.login] += amount

        found, err = figures(start, end, until=until)
        if err:
            raise CommandError(f"MT5's deals could not be read: {err}")
        after_end, e1 = changes_after(end, until)
        after_open, e2 = changes_after(start - timedelta(days=1), until)
        if e1 or e2:
            raise CommandError(f"MT5's deals could not be read: {e1 or e2}")
        zero = {"balance": 0.0, "credit": 0.0}
        tot = defaultdict(float)
        diffs = []
        for r in rows:
            f = found.get(r["login"], {})
            for k in ("gross", "swap", "commission", "fees"):
                tot[k] += f.get(k, 0.0)
        for r in rows:
            l, reg = r["login"], r["registration"]
            close = (r["balance"] or 0) - after_end.get(l, zero)["balance"]
            opened_during = bool(reg and reg >= day_start)
            opening = 0.0 if opened_during else (r["balance"] or 0) - after_open.get(l, zero)["balance"]
            f = found.get(l, {"deposits": 0.0, "withdrawals": 0.0, "pl": 0.0})
            residual = close - opening - f["deposits"] + f["withdrawals"] - f["pl"]
            tot["opening"] += opening
            tot["deposits"] += f["deposits"]
            tot["withdrawals"] += f["withdrawals"]
            tot["pl"] += f["pl"]
            tot["closing"] += close
            tot["residual"] += residual
            tot["explained"] += explained.get(l, 0.0)
            gap = residual - explained.get(l, 0.0)
            if abs(gap) > 0.01:
                diffs.append((l, round(gap, 2), round(residual, 2), round(explained.get(l, 0.0), 2),
                              "opened during the dates (its opening was taken as 0)" if opened_during else ""))

        w(f"Bridge check {start:%d %b %Y} to {end:%d %b %Y} (MT5 server days), {len(rows)} USD account(s){', demo included' if with_demo else ', demo left out'}"
          f"{'; types: ' + ', '.join(types) if types else ''}")
        w("")
        w("Deals in the dates, as MT5 booked them (balance effect = profit + swap + commission + fee):")
        for action, (n, amount) in sorted(by_action.items()):
            w(f"  {ACTIONS.get(action, 'Action ' + str(action)):38s} {n:>8,d} deals {amount:>16,.2f}")
        w("")
        w("The bridge as the page works it out:")
        w(f"  Balance at the start        {tot['opening']:>16,.2f}")
        w(f"  + Deposits                  {tot['deposits']:>16,.2f}")
        w(f"  - Withdrawals               {tot['withdrawals']:>16,.2f}")
        w(f"  + Trading result            {tot['pl']:>16,.2f}   (trade profit {tot['gross']:,.2f}, swap {tot['swap']:,.2f}, "
          f"commission {tot['commission']:,.2f}, fees {tot['fees']:,.2f})")
        w(f"  + Other (balancing number)  {tot['residual']:>16,.2f}")
        w(f"  = Balance at the end        {tot['closing']:>16,.2f}")
        w("")
        gap = round(tot["residual"] - tot["explained"], 2)
        w(f"'Other' counted straight from the deals (charges, corrections, bonus, commissions, taxes ...): {tot['explained']:,.2f}")
        w(f"'Other' as the page shows it (what is left over):                                          {tot['residual']:,.2f}")
        w(f"Difference: {gap:,.2f}   " + ("-> the bridge is exact: every dollar of 'Other' is a real deal." if abs(gap) <= 1.0 else
                                          "-> NOT exact: something is missing from the picture (see the accounts below)."))
        if diffs:
            diffs.sort(key=lambda x: -abs(x[1]))
            w(f"Accounts where the leftover differs from their own deals: {len(diffs)}")
            for l, g, res, exp, why in diffs[:opts["show"]]:
                w(f"  {l} | leftover {res:,.2f} | own other-deals {exp:,.2f} | difference {g:,.2f}" + (f" | {why}" if why else ""))
        w("Nothing was changed.")
