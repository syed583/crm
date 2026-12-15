"""manage.py check_balance_walk: the balance of every real USD account walked from the start to the end of the dates and compared with MT5. Reads only.

    manage.py check_balance_walk --from 2026-09-01 --to 2026-12-12
    manage.py check_balance_walk --from 2026-09-01 --to 2026-12-12 --show 40

Reads the accounts and the deals the All MT5 accounts page reads, and MT5's own end-of-day reports (a read request of the Manager API). It writes nothing
to MT5, the database or any file. No name, e-mail, password or token is printed: logins and amounts only.
"""

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError

from mt5 import balance_walk


def _ts(d, t):
    return calendar.timegm(datetime.combine(d, t, tzinfo=timezone.utc).utctimetuple())


def _day(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise CommandError(f"'{text}' is not a date. Write it like 2026-12-12.") from None


def pick_report(reports, candidates, page_balances):
    """MT5 may stamp a day's report with that day or the next: keep the stamp whose accounts agree with the page more often (said in the output)."""
    by_day = defaultdict(dict)
    for d in reports:
        stamp = datetime.fromtimestamp(d.time, tz=timezone.utc).date()
        old = by_day[stamp].get(d.login)
        if old is None or d.time > old.time:
            by_day[stamp][d.login] = d
    best, hits_best = None, -1
    for stamp in candidates:
        rep = by_day.get(stamp, {})
        hits = sum(1 for login, v in page_balances.items() if login in rep and abs(rep[login].balance - v) <= 0.01)
        if hits > hits_best:
            best, hits_best = stamp, hits
    return best, {login: d.balance for login, d in by_day.get(best, {}).items()}, {k: len(v) for k, v in by_day.items()}


class Command(BaseCommand):
    help = "Walk each real USD account's balance over the dates and compare with MT5 (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="first", required=True, help="first day, YYYY-MM-DD (MT5 server clock)")
        parser.add_argument("--to", dest="last", required=True, help="last day, YYYY-MM-DD")
        parser.add_argument("--show", type=int, default=25, help="how many accounts that do not add up to list")

    def handle(self, *args, **o):
        from clients.views_staff import ACCOUNT_TYPES, MT5_USERS_CACHE_KEY, _mt5_users_rows
        from mt5.manager_service import ManagerServiceError, get_manager_service
        from mt5.period import read_period
        first, last = _day(o["first"]), _day(o["last"])
        if not first <= last or (last - first).days > 366:
            raise CommandError("--from must not be after --to, and the days must be 367 at most.")
        w = self.stdout.write
        cache.delete(MT5_USERS_CACHE_KEY)
        try:
            data = _mt5_users_rows()
        except ManagerServiceError as exc:
            raise CommandError(f"MT5 could not be read: {exc}")
        until = data.get("server_now")
        accounts = [r for r in data["rows"] if ACCOUNT_TYPES["real"][1](r) and r["currency"] == "USD"]
        figures, after_end, after_open, error = read_period(first, last, until)
        if error:
            raise CommandError(f"MT5's deals could not be read: {error}")
        pre = balance_walk.reconcile(accounts, figures, after_end, after_open, first, last)
        prev = first - timedelta(days=1)
        report_open = report_close = None
        stamps = {}
        try:
            with get_manager_service() as svc:
                reports = svc.daily_reports("*", _ts(prev, time.min), _ts(last + timedelta(days=1), time.max))
        except ManagerServiceError as exc:
            reports = []
            w(f"MT5's daily reports could not be read ({exc}); only the walk is checked.")
        if reports:
            s_open, report_open, c1 = pick_report(reports, (prev, first), {x["login"]: x["open"] for x in pre["rows"]})
            s_close, report_close, c2 = pick_report(reports, (last, last + timedelta(days=1)), {x["login"]: x["close"] for x in pre["rows"]})
            stamps = {"open": s_open, "close": s_close}
        result = balance_walk.reconcile(accounts, figures, after_end, after_open, first, last, report_open, report_close)
        self.render(result, first, last, stamps, len(reports), until, o["show"])

    def render(self, res, first, last, stamps, n_reports, until, show):
        w = self.stdout.write
        w(f"Balance walk of real USD accounts, {first:%d %b %Y} to {last:%d %b %Y} (MT5 server clock). Accounts walked: {len(res['rows'])}"
          f" (left out as opened after the last day: {res['skipped_opened_later']}). Demo, non-USD accounts and archived accounts are not in it.")
        w(f"MT5 daily reports read: {n_reports}." + (f" Start balance taken from the reports stamped {stamps['open']:%d %b}, end balance from those stamped {stamps['close']:%d %b} (the stamp that agrees more often)." if stamps else ""))
        t = res["totals"]
        w("")
        w("Balance walk, all accounts together:")
        for label, key in (("Balance at the start", "open"), ("+ Deposits", "deposits"), ("- Withdrawals", "withdrawals"), ("+ Trade profit", "gross"), ("+ Swap", "swap"),
                           ("+ Commission", "commission"), ("+ Fees", "fees"), ("+ Other (counted from MT5's own charge/correction/bonus deals)", "other"),
                           ("= Walk", "walk"), ("Balance at the end", "close"), ("Difference (end - walk)", "diff")):
            w(f"  {label:<62} {t[key]:>18,.2f}")
        w(f"  Credit (kept apart, not in the walk): given {t['credit_in']:,.2f}, removed {t['credit_out']:,.2f}")
        w(f"  The balancing figure the page used to show as 'Other': {t['plug']:,.2f}")
        w("")
        w(f"{'Check':<70} {'Expected':>16} {'Actual':>16} {'Difference':>12}  Status")
        for c in res["checks"]:
            fmt = lambda v: "" if v is None else (f"{v:,.2f}" if isinstance(v, float) or abs(v) > 99 else f"{v}")   # noqa: E731
            w(f"{c['check'][:70]:<70} {fmt(c['expected']):>16} {fmt(c['actual']):>16} {fmt(c['difference']):>12}  {c['status']}" + (f"   ({c['note']})" if c["note"] else ""))
        bad = [x for x in res["rows"] if abs(x["diff"]) >= balance_walk.TOL or any(x.get(k) not in (None, 0.0) and abs(x[k]) >= balance_walk.TOL for k in ("diff_open", "diff_close"))]
        w("")
        if not bad:
            w("Every account adds up to 0.00" + (" and agrees with MT5's reports." if stamps else "."))
        else:
            bad.sort(key=lambda x: -max(abs(x["diff"]), abs(x.get("diff_close") or 0), abs(x.get("diff_open") or 0)))
            w(f"Accounts that do not add up or do not agree with MT5: {len(bad)} (largest {min(show, len(bad))}):")
            for x in bad[:show]:
                w(f"  {x['login']} | walk difference {x['diff']:,.2f} | start {x['open']:,.2f} vs MT5 {x['mt5_open'] if x['mt5_open'] is not None else 'none'}"
                  f" | end {x['close']:,.2f} vs MT5 {x['mt5_close'] if x['mt5_close'] is not None else 'none'}")
                for why in balance_walk.causes(x):
                    w(f"      - {why}")
        w(f"Read at server time {datetime.fromtimestamp(until, tz=timezone.utc):%d %b %Y %H:%M:%S}." if until else "")
        w("Nothing was changed.")
