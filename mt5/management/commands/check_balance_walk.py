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
        parser.add_argument("--login", type=int, action="append", default=[], help="list this account's deals of the days, to 6 decimals (repeat for more accounts)")
        parser.add_argument("--missing", action="store_true", help="list the accounts that have no MT5 report for the last day, with their balance at the end")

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
        if o["missing"]:
            self.render_missing(result, o["show"] if o["show"] > 25 else 200)
        for login in o["login"]:
            self.render_login(login, result, first, last, until)

    def render_missing(self, res, show):
        w = self.stdout.write
        miss = balance_walk.without_end_report(res["rows"])
        w("")
        w(f"Accounts with no MT5 report for the last day: {len(miss)} of {len(res['rows'])}. Their balances at the end add up to {sum(x['close'] for x in miss):,.2f}"
          f" (negative: {sum(1 for x in miss if x['close'] < 0)} accounts, {sum(x['close'] for x in miss if x['close'] < 0):,.2f}; zero: {sum(1 for x in miss if x['close'] == 0)}; positive: {sum(1 for x in miss if x['close'] > 0)}).")
        w(f"  {'login':>8} | {'group':<34} | {'book':<5} | {'start':>10} | {'end':>10} | walk difference")
        for x in miss[:show]:
            w(f"  {x['login']:>8} | {x['group'][:34]:<34} | {x['book'] or '-':<5} | {x['open']:>10,.2f} | {x['close']:>10,.2f} | {x['diff']:,.2f}")
        if len(miss) > show:
            w(f"  ... and {len(miss) - show} more (use --show to list more)")

    def render_login(self, login, res, first, last, until):
        from mt5.manager_service import ManagerServiceError, get_manager_service
        w = self.stdout.write
        row = next((x for x in res["rows"] if x["login"] == login), None)
        w("")
        w(f"Account {login}: deals of {first:%d %b %Y} to {last:%d %b %Y}, each amount as MT5 gives it (6 decimals). No name or comment is printed.")
        if row is None:
            w("  This account is not in the walk (not a real USD account, or opened after the last day).")
            return
        frm, to = _ts(first, time.min), _ts(last, time.max)
        try:
            with get_manager_service() as svc:
                deals = svc.deals(login, frm, (until or to) + 1)
        except ManagerServiceError as exc:
            w(f"  The deals could not be read: {exc}")
            return
        d = balance_walk.deal_lines(deals, frm, to)
        w(f"  {'time (MT5 server)':<19} | {'ticket':>9} | {'kind':<17} | {'symbol':<8} | {'lots':>6} | {'profit':>12} | {'swap':>10} | {'commission':>11} | {'fee':>9} | {'total':>12}")
        for x in d["lines"]:
            stamp = datetime.fromtimestamp(x["time"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            w(f"  {stamp:<19} | {x['ticket']:>9} | {x['action'] + (' (credit)' if x['credit'] else ''):<17} | {x['symbol'][:8]:<8} | {x['lots']:>6.2f} | {x['profit']:>12.6f} | {x['swap']:>10.6f} | {x['commission']:>11.6f} | {x['fee']:>9.6f} | {x['total']:>12.6f}")
        if d["after"]:
            w(f"  Deals after the last day (they move the balance now, not the balance at the end): {len(d['after'])}, total {sum(x['total'] for x in d['after']):,.6f}")
        p = d["parts"]
        w(f"  Sums of the {d['money_deals']} balance deals (credit deals left out): profit {p['profit']:.6f}, swap {p['swap']:.6f}, commission {p['commission']:.6f}, fee {p['fee']:.6f}; all together {d['raw_total']:.6f}")
        w(f"  Rounded to the cent: each deal on its own then added {d['each_deal_rounded']:,.2f}; the four parts each rounded then added {d['parts_rounded']:,.2f}; the whole sum rounded {round(d['raw_total'], 2):,.2f}")
        w(f"  The walk: start {row['open']:,.2f} + deposits {row['deposits']:,.2f} - withdrawals {row['withdrawals']:,.2f} + profit {row['gross']:,.2f} + swap {row['swap']:,.2f} + commission {row['commission']:,.2f}"
          f" + fees {row['fees']:,.2f} + other {row['other']:,.2f} = {row['walk']:,.2f}; balance at the end {row['close']:,.2f}; difference {row['diff']:,.2f}")
        w(f"  The commission of each deal to the cent, as MT5 books it, then everything added: {d['as_mt5_books']:,.2f}. This is what the page now uses.")
        gap = round(d["raw_total"] - (row["close"] - row["open"]), 6)
        w(f"  The deals' own total less the balance move of the days (from the balance now): {gap:,.6f}" + ("  <- this is rounding" if abs(gap) < 0.05 and abs(row["diff"]) < 0.05 else ""))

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
