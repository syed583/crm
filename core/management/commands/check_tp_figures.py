"""manage.py check_tp_figures: cross-check the trade bridge's deals against MT5's record of the same deals, and the slippage figure of the All MT5 accounts page.

    manage.py check_tp_figures --from 2026-12-10 --to 2026-12-12      UTC days, both included; up to 120 days

Reads only (GetDeals and GetDealsData). Nothing is written. No login, name, password or token is printed. See portal/tp_check.py for what each line means."""

from datetime import date, datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from portal import tp_api
from portal.bridge import BridgeError
from portal.tp_check import cross_check


def _day(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise CommandError(f"'{text}' is not a date. Write it like 2026-12-12.") from None


class Command(BaseCommand):
    help = "Cross-check the trade bridge's deals and slippage against MT5 (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="first", required=True, help="first UTC day, YYYY-MM-DD")
        parser.add_argument("--to", dest="last", required=True, help="last UTC day, YYYY-MM-DD")
        parser.add_argument("--platform", default="", help="default TP_PLATFORM_NAME")

    def handle(self, *args, **o):
        first, last = _day(o["first"]), _day(o["last"])
        if not first <= last or (last - first).days > 119:
            raise CommandError("--from must not be after --to, and the days must be 120 at most.")
        platform = o["platform"] or settings.TP_PLATFORM_NAME
        if not platform:
            raise CommandError("Say which platform: --platform \"MT5 Live\", or set TP_PLATFORM_NAME in .env.")
        start, end = datetime(first.year, first.month, first.day), datetime(last.year, last.month, last.day) + timedelta(days=1)
        try:
            tp_rows = tp_api.in_days(lambda a, b: tp_api.deals(platform, a, b), start, end)
            mt5_rows = tp_api.in_days(lambda a, b: tp_api.mt5_deals(platform, a, b), start, end)
        except BridgeError as exc:
            raise CommandError(str(exc)) from None
        r = cross_check(tp_rows, mt5_rows)
        w = self.stdout.write
        verdict = lambda ok: "OK   " if ok else "CHECK"                                                    # noqa: E731
        w(f"{platform}, UTC days {first} to {last}\n")
        w(f"{verdict(r['tp_unmatched'] == 0)} TP deals {r['tp_rows']:,}, MT5 deals {r['mt5_rows']:,}; matched on the MT5 deal number {r['matched']:,}; "
          f"TP deals with no MT5 twin {r['tp_unmatched']:,}; MT5 deals with no TP row {r['mt5_unmatched']:,}")
        w(f"{verdict(r['price_different'] == 0)} Price: the TP's executed price equals MT5's deal price on {r['price_checked'] - r['price_different']:,} of {r['price_checked']:,}")
        for x in r["price_examples"]:
            w(f"        TP {x['tp']} deal {x['deal']} {x['symbol']} {x['side']}: TP {x['tp_price']} MT5 {x['mt5_price']}")
        w(f"{verdict(r['side_different'] == 0)} Side (buy or sell) differs on {r['side_different']:,} deals")
        w(f"{verdict(r['size_different'] == 0)} Size: TP volume / contract size equals MT5 lots on {r['size_checked'] - r['size_different']:,} of {r['size_checked']:,}")
        for x in r["size_examples"]:
            w(f"        TP {x['tp']} {x['symbol']}: TP {x['tp_lots']} lots, MT5 {x['mt5_lots']} lots")
        w(f"{verdict(r['profit_different'] == 0)} Profit: TP trader profit differs from MT5 profit by more than 0.01 on {r['profit_different']:,} deals")
        for x in r["profit_examples"]:
            w(f"        TP {x['tp']} deal {x['deal']} {x['symbol']}: TP {x['tp_profit']:,.2f} MT5 {x['mt5_profit']:,.2f}")
        names = {"a": "A-book LP (BookType 2)", "b": "B-book LP (BookType 1)"}
        for key, b in sorted(r["books"].items()):
            w(f"       {names.get(key, key)}: {b['deals']:,} deals; profit TP {b['tp_profit']:,.2f} / MT5 {b['mt5_profit']:,.2f}; MT5 swap {b['mt5_swap']:,.2f}, commission {b['mt5_commission']:,.2f}")
        w("")
        w("Slippage (market orders; positive = worse for the clients), as the page works it out:")
        for key in ("a", "b"):
            s, alt = r["slippage"][key], r["slippage_by_tp"][key]
            w(f"{verdict(abs(s['money'] - alt['money']) <= 0.5)} {key.upper()}-book: {s['money']:,.2f} with MT5's price and lots (what the page shows); {alt['money']:,.2f} with the TP row's own price and volume   "
              f"({s['deals']:,} market orders: {s['worse']:,} worse, {s['better']:,} better, {s['same']:,} same; {s['left_out']:,} others left out)")
        w(f"{verdict(not r['rate_odd'])} Dollar rate of pairs ending in USD is 1" + ("" if not r["rate_odd"] else ": not 1 for " + ", ".join(f"{x['symbol']} ({x['rate']})" for x in r["rate_odd"])))
        w(f"       Clock: TP deal time minus MT5 deal time, middle value: {r['clock_hours']} hours" if r["clock_hours"] is not None else "       Clock: the times could not be read")
        w(f"       TP rows that share an MT5 deal with an earlier row (a deal filled in pieces; the page counts such a deal once, with MT5's whole lots): {r['tp_rows_sharing_a_deal']:,}")
        w("\nThe deals that weigh most in the slippage, as the page counts them (check a few by hand; 'MT5' = price and lots from MT5):")
        for x in r["biggest_slippage"]:
            w(f"  TP {x['tp']} {x['book']} {x['symbol']} {x['side']} {x['type']}: request {x['request']}, executed {x['executed']}, gap {x['gap']}, size {x['volume']} units"
              f"{' (MT5)' if x['from_mt5'] else ''}, rate {x['rate']} -> {x['money']:,.2f}")
        w("\nNothing was changed.")
