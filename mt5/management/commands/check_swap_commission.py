"""Where do swap and commission of the A-book and B-book sheet come from? Read only: nothing is written, nobody's name or email is printed.

It reads every deal MT5 booked between two days (days on the MT5 server's clock, like the sheet) straight from the Manager API and adds
swap, commission and fees up in every way that could explain a difference with a report you made by hand:

  1. the sheet's own totals (USD accounts, not demo, opened by the last day), A-book and B-book, the way the page adds them up;
  2. the accounts the sheet leaves out (demo, other currency, opened after the days, no longer on the server), each with its own swap and commission;
  3. swap and commission by server day (Monday, Tuesday ...), so a day can be compared with MT5;
  4. entries that are not trades: charges, corrections, commission charges booked as their own deal (they are "Other" on the sheet, not "Commission");
  5. swap accrued on positions that are still open (not booked yet, so not in any deal).

    python manage.py check_swap_commission --from 2026-12-14 --to 2026-12-16
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError

from mt5.period import CREDIT_ACTIONS, cents

ACTION_NAMES = {2: "balance (deposit/withdrawal)", 3: "credit", 4: "charge", 5: "correction", 6: "bonus", 7: "commission charge", 8: "daily commission",
                9: "monthly commission", 10: "agent daily commission", 11: "agent monthly commission", 12: "interest rate", 15: "dividend",
                16: "dividend franked", 17: "tax", 18: "guarantee", 19: "credit (stop-out)", 20: "compensation credit"}


def _blank() -> dict:
    return {"deals": 0, "lots": 0.0, "gross": 0.0, "swap": 0.0, "commission": 0.0, "fees": 0.0}


def _add(bucket: dict, d) -> None:
    bucket["deals"] += 1
    bucket["lots"] += d.volume_lots
    bucket["gross"] += d.profit
    bucket["swap"] += d.swap
    bucket["commission"] += cents(d.commission)
    bucket["fees"] += d.fee


def analyse(rows: list[dict], deals: list, positions: list, start: date, end: date) -> dict:
    """The figures behind the printout. rows: the page's account rows (login, group, book "A"/"B"/other, currency, kind, registration);
    deals: every MT5 deal of the days; positions: the open positions now."""
    by_login = {r["login"]: r for r in rows}
    day_end = datetime.combine(end, time.max, tzinfo=timezone.utc)
    first = calendar.timegm(datetime.combine(start, time.min, tzinfo=timezone.utc).utctimetuple())
    last = calendar.timegm(day_end.utctimetuple())

    def klass(login: int) -> str:
        r = by_login.get(login)
        if r is None:
            return "not on the server list now"
        if r["currency"] != "USD":
            return "other currency"
        if r["kind"] == "demo":
            return "demo"
        if r.get("registration") and r["registration"] > day_end:
            return "opened after the last day"
        return "counted"

    def side_of(login: int, d) -> str:
        r = by_login.get(login)
        book = r["book"] if r else ""
        if book in ("A", "B"):
            return book
        return "A" if d.price_gateway > 0 else "B"            # a mixed account: the deals with a provider price are A-book

    out = {"classes": defaultdict(lambda: {"A": _blank(), "B": _blank()}), "days": defaultdict(lambda: {"A": _blank(), "B": _blank()}),
           "other": defaultdict(lambda: {"deals": 0, "profit": 0.0, "swap": 0.0, "commission": 0.0, "fees": 0.0}),
           "entries": defaultdict(lambda: {"deals": 0, "swap_deals": 0, "swap": 0.0, "comm_deals": 0, "commission": 0.0}), "open": defaultdict(lambda: {"positions": 0, "swap": 0.0})}
    for d in deals:
        if not first <= d.time <= last:                          # only the days asked for, both ends included
            continue
        if d.action in (0, 1):
            c = klass(d.login)
            side = side_of(d.login, d)
            _add(out["classes"][c][side], d)
            if c == "counted":
                day = datetime.fromtimestamp(d.time, tz=timezone.utc).date()
                _add(out["days"][day][side], d)
                e = out["entries"][d.entry]
                e["deals"] += 1
                e["swap_deals"] += 1 if d.swap else 0
                e["swap"] += d.swap
                e["comm_deals"] += 1 if d.commission else 0
                e["commission"] += cents(d.commission)
        elif d.action not in (2, 3, *CREDIT_ACTIONS) or d.swap or d.commission or d.fee:
            o = out["other"][(klass(d.login), d.action)]
            o["deals"] += 1
            o["profit"] += d.profit
            o["swap"] += d.swap
            o["commission"] += cents(d.commission)
            o["fees"] += d.fee
    for p in positions:
        c = klass(p.login)
        r = by_login.get(p.login)
        side = r["book"] if r and r["book"] in ("A", "B") else "mixed or not set (cannot be split)"
        out["open"][(c, side)]["positions"] += 1
        out["open"][(c, side)]["swap"] += p.swap
    return out


def _money(v: float) -> str:
    return f"{v:,.2f}"


class Command(BaseCommand):
    help = "Read only: add up swap and commission of the A-book and B-book sheet every possible way, straight from MT5."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", required=True, help="first day, YYYY-MM-DD (MT5 server clock)")
        parser.add_argument("--to", dest="end", required=True, help="last day, YYYY-MM-DD (whole day, included)")

    def handle(self, *args, **opts):
        from clients.views_staff import MT5_USERS_CACHE_KEY, _mt5_users_rows
        from mt5.manager_service import ManagerServiceError, get_manager_service

        try:
            start, end = date.fromisoformat(opts["start"]), date.fromisoformat(opts["end"])
        except ValueError:
            raise CommandError("Dates are YYYY-MM-DD.")
        if end < start:
            raise CommandError("--to is before --from.")
        cache.delete(MT5_USERS_CACHE_KEY)                       # read MT5 now, not the one-minute copy
        rows = _mt5_users_rows()["rows"]
        frm = calendar.timegm(datetime.combine(start, time.min, tzinfo=timezone.utc).utctimetuple())
        to = calendar.timegm(datetime.combine(end, time.max, tzinfo=timezone.utc).utctimetuple())
        try:
            with get_manager_service() as svc:
                now = svc.server_time()
                deals = svc.deals_in_group("*", frm, min(to, now), strict=True)
                positions = svc.positions_in_group("*")
        except ManagerServiceError as exc:
            raise CommandError(f"MT5 could not be read: {exc}")
        res = analyse(rows, deals, positions, start, end)
        w = self.stdout.write
        w(f"MT5 deals {start} to {end} (server clock): {len(deals)} deals read, {len(rows)} accounts on the server now. Read only, nothing written.")
        w("Commission is each deal's commission to the cent, as the sheet does. 'fees' are MT5's separate Fee field. Sheet commission = commission + fees.")
        w("")
        w("1. SHEET FIGURES (USD, not demo, opened by the last day)  -- compare these with the page")
        for side in ("A", "B"):
            b = res["classes"]["counted"][side]
            w(f"   {side}-book: lots {b['lots']:.2f}  trade profit {_money(b['gross'])}  swap {_money(b['swap'])}  commission {_money(b['commission'])}  fees {_money(b['fees'])}  "
              f"commission+fees {_money(b['commission'] + b['fees'])}  ({b['deals']} deals)")
        w("")
        w("2. LEFT OUT OF THE SHEET (swap / commission+fees, A-book side then B-book side)")
        for c, sides in sorted(res["classes"].items()):
            if c == "counted":
                continue
            a, b = sides["A"], sides["B"]
            w(f"   {c}: A swap {_money(a['swap'])} comm {_money(a['commission'] + a['fees'])} ({a['deals']} deals) | B swap {_money(b['swap'])} comm {_money(b['commission'] + b['fees'])} ({b['deals']} deals)")
        everything = {s: _blank() for s in "AB"}
        for sides in res["classes"].values():
            for s in "AB":
                for k in everything[s]:
                    everything[s][k] += sides[s][k]
        for s in "AB":
            w(f"   ALL accounts, {s}-book: swap {_money(everything[s]['swap'])}  commission+fees {_money(everything[s]['commission'] + everything[s]['fees'])}  trade profit {_money(everything[s]['gross'])}")
        w("")
        w("3. BY SERVER DAY (counted accounts): swap | commission+fees | trade profit")
        day = start
        while day <= end:
            d = res["days"].get(day)
            if d:
                w(f"   {day:%a %d %b}: A {_money(d['A']['swap'])} | {_money(d['A']['commission'] + d['A']['fees'])} | {_money(d['A']['gross'])}      "
                  f"B {_money(d['B']['swap'])} | {_money(d['B']['commission'] + d['B']['fees'])} | {_money(d['B']['gross'])}")
            else:
                w(f"   {day:%a %d %b}: no trade deals")
            day += timedelta(days=1)
        w("")
        w("4. ENTRIES THAT ARE NOT TRADES (count as 'Other' on the sheet): class, kind, deals, profit, swap, commission, fees")
        if not res["other"]:
            w("   none")
        for (c, action), o in sorted(res["other"].items(), key=lambda kv: (kv[0][0], kv[0][1])):
            w(f"   {c}, {ACTION_NAMES.get(action, 'action ' + str(action))}: {o['deals']} deals, profit {_money(o['profit'])}, swap {_money(o['swap'])}, commission {_money(o['commission'])}, fees {_money(o['fees'])}")
        w("")
        w("5. WHERE MT5 BOOKS THEM (counted accounts): entry 0 = in, 1 = out, 2 = in/out, 3 = out by")
        for entry, e in sorted(res["entries"].items()):
            w(f"   entry {entry}: {e['deals']} deals; swap on {e['swap_deals']} of them = {_money(e['swap'])}; commission on {e['comm_deals']} of them = {_money(e['commission'])}")
        w("")
        w("6. SWAP ON POSITIONS STILL OPEN NOW (accrued, not booked in any deal yet, so not in the sheet)")
        if not res["open"]:
            w("   no open positions")
        for (c, side), o in sorted(res["open"].items()):
            w(f"   {c}, {side}: {o['positions']} positions, swap so far {_money(o['swap'])}")
        w("")
        w("Send this whole output back. To find the account behind a difference, compare MT5's own report of the same dates with section 1.")
