"""Show the spread and the slippage MT5 recorded on each trade, per symbol, read only.

Every deal carries the market bid and ask on the server at the moment it was executed, and, for a hedged (A-book) deal, the price the
liquidity provider gave. From that:

    spread           = ask - bid at the moment of the deal                    (in points: price units of the symbol's last digit)
    slippage         = executed price against the market quote at that moment (buy: price - ask, sell: bid - price;
                       positive = worse for the client)
    LP difference    = executed price against the liquidity provider's price   (buy: price - LP price, sell: LP price - price;
                       positive = the broker kept it, negative = the broker passed on an improvement)

Nothing is changed. Points, not money: use this to see that the data is really there and looks right before it is added to the finance
pages. Logins are never printed.

    manage.py check_trade_costs --from 2026-12-01 --to 2026-12-12
    manage.py check_trade_costs --from 2026-12-01 --to 2026-12-12 --type real_a --top 25
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timezone

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError


def _ts(d: date, t: time) -> int:
    return calendar.timegm(datetime.combine(d, t, tzinfo=timezone.utc).utctimetuple())


class Command(BaseCommand):
    help = "Show the spread and slippage MT5 recorded on each trade, per symbol (read only, in points)."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", required=True, help="first day, YYYY-MM-DD")
        parser.add_argument("--to", dest="end", required=True, help="last day, YYYY-MM-DD")
        parser.add_argument("--type", action="append", default=[], help="account type like the page (real, real_a, real_b, demo ...); default real")
        parser.add_argument("--top", type=int, default=15, help="how many symbols to list (most traded first)")
        parser.add_argument("--worst", type=int, default=10, help="how many of the worst fills to list (0 for none)")

    def handle(self, *args, **opts):
        from clients.views_staff import ACCOUNT_TYPES, MT5_USERS_CACHE_KEY, _mt5_users_rows
        from mt5.manager_service import ManagerServiceError, get_manager_service
        try:
            start, end = date.fromisoformat(opts["start"]), date.fromisoformat(opts["end"])
        except ValueError:
            raise CommandError("--from and --to must look like 2026-12-01")
        if start > end:
            start, end = end, start
        types = opts["type"] or ["real"]
        bad = [t for t in types if t not in ACCOUNT_TYPES]
        if bad:
            raise CommandError(f"Unknown type {bad}. Use: {', '.join(ACCOUNT_TYPES)}")
        w = self.stdout.write
        cache.delete(MT5_USERS_CACHE_KEY)
        try:
            rows = _mt5_users_rows()["rows"]
            logins = {r["login"] for r in rows if any(ACCOUNT_TYPES[t][1](r) for t in types)}
            with get_manager_service() as svc:
                deals = svc.deals_in_group("*", _ts(start, time.min), _ts(end, time.max), strict=True)
        except ManagerServiceError as exc:
            raise CommandError(f"MT5 could not be read: {exc}")

        from mt5.tradecosts import aggregate
        data = aggregate(deals, logins, worst=max(opts["worst"], 0))
        trades, quoted, trusted = data["trades"], data["quoted"], data["money_trusted"]
        w(f"Trade costs {start:%d %b %Y} to {end:%d %b %Y}, account types: {', '.join(types)}, {len(logins)} account(s). In points; nothing was changed.")
        w(f"Trades (buy and sell deals): {trades:,}   carrying the market quote at that moment: {quoted:,} "
          f"({(100 * quoted / trades) if trades else 0:.0f}%)")
        if trades and not quoted:
            w("MT5 gave no market quote on these deals, so the real spread and slippage cannot be shown from them.")
        c = data["check"]
        if c["ratio"] is None:
            w("Dollar check: MT5 gave no tick data on closed trades, so money is not shown.")
        else:
            w(f"Dollar check: the money formula reproduces MT5's booked profit on {c['agreed']:,} of {c['tested']:,} closed trades ({100 * c['ratio']:.1f}%): "
              + ("passed, dollars are shown." if trusted else "NOT passed, dollars are hidden."))
        if quoted:
            w(f"Dollars could be worked out for {data['money_trades']:,} of {quoted:,} trades ({100 * data['money_trades'] / quoted:.0f}%). "
              + (f"A dash means MT5 gave no tick or contract data on that symbol's deals ({len(data['no_money_symbols'])} symbol(s)); no figure is invented for it."
                 if data["no_money_symbols"] else "Every symbol has dollar figures."))
        w("")
        head = f"{'Symbol':<14}{'Trades':>8}{'with quote':>12}{'avg spread':>12}{'avg slippage':>14}{'worse for client':>18}{'hedged':>8}{'avg vs LP':>11}{'median slip':>13}"
        if trusted:
            head += f"{'spread paid':>13}{'slippage':>11}{'kept vs LP':>12}"
        w(head)
        for sy in data["symbols"][:max(opts["top"], 1)]:
            line = (f"{sy['symbol']:<14}{sy['trades']:>8,}{sy['quoted']:>12,}{sy['spread_pts']:>12.1f}{sy['slip_pts']:>14.2f}"
                    f"{sy['worse_pct']:>17.0f}%{sy['hedged']:>8,}{sy['lp_pts']:>11.2f}{sy['median_slip_pts']:>13.2f}")
            if trusted:
                cell = lambda v, width: f"{'-':>{width}}" if v is None else f"{v:>{width},.0f}"           # noqa: E731
                line += cell(sy["spread_usd"], 13) + cell(sy["slip_usd"], 11) + cell(sy["lp_usd"], 12)
            w(line)
        if len(data["symbols"]) > opts["top"]:
            w(f"... and {len(data['symbols']) - opts['top']} more symbol(s) (use --top {len(data['symbols'])})")
        if data["worst"]:
            w("")
            w(f"The {len(data['worst'])} worst fills against the quote (deal | symbol | side | lots | bid / ask then | executed | slippage points | cost):")
            for x in data["worst"]:
                w(f"  {x['ticket']} | {x['symbol']} | {x['side']} | {x['lots']:.2f} | {x['bid']} / {x['ask']} | {x['price']} | {x['slip_pts']:.1f} | "
                  f"{x['slip_usd']:,.2f}" if trusted else
                  f"  {x['ticket']} | {x['symbol']} | {x['side']} | {x['lots']:.2f} | {x['bid']} / {x['ask']} | {x['price']} | {x['slip_pts']:.1f} | -")
        if data["worst_no_money"]:
            w("")
            w(f"The {len(data['worst_no_money'])} worst fills on symbols with no dollar value (ranked by points):")
            for x in data["worst_no_money"]:
                w(f"  {x['ticket']} | {x['symbol']} | {x['side']} | {x['lots']:.2f} | {x['bid']} / {x['ask']} | {x['price']} | {x['slip_pts']:.1f}")
        w("")
        w("avg spread: ask - bid at the moment of the deal.  avg slippage: executed price against that quote, positive = worse for the client.")
        w("avg vs LP: executed price against the liquidity provider's price on hedged (A-book) deals, positive = the broker kept it.")
        w("median slip: the middle slippage; far from the average when a few large fills pull it.")
        w("Nothing was changed.")
