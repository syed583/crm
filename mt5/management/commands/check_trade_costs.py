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


def costs_of(deal) -> dict | None:
    """The spread, slippage and LP difference of one buy or sell deal in points, or None when MT5 gave no quote for it."""
    if deal.action not in (0, 1) or deal.market_bid <= 0 or deal.market_ask <= 0 or deal.digits <= 0 or deal.price <= 0:
        return None
    point = 10.0 ** -deal.digits
    buy = deal.action == 0
    out = {"spread": (deal.market_ask - deal.market_bid) / point,
           "slip": ((deal.price - deal.market_ask) if buy else (deal.market_bid - deal.price)) / point, "lp": None}
    if deal.price_gateway > 0:
        out["lp"] = ((deal.price - deal.price_gateway) if buy else (deal.price_gateway - deal.price)) / point
    return out


class Command(BaseCommand):
    help = "Show the spread and slippage MT5 recorded on each trade, per symbol (read only, in points)."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", required=True, help="first day, YYYY-MM-DD")
        parser.add_argument("--to", dest="end", required=True, help="last day, YYYY-MM-DD")
        parser.add_argument("--type", action="append", default=[], help="account type like the page (real, real_a, real_b, demo ...); default real")
        parser.add_argument("--top", type=int, default=15, help="how many symbols to list (most traded first)")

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

        per = defaultdict(lambda: {"deals": 0, "quoted": 0, "spread": 0.0, "slip": 0.0, "worse": 0, "hedged": 0, "lp": 0.0})
        trades = quoted = 0
        for d in deals:
            if d.login not in logins or d.action not in (0, 1):
                continue
            trades += 1
            row = per[d.symbol]
            row["deals"] += 1
            c = costs_of(d)
            if c is None:
                continue
            quoted += 1
            row["quoted"] += 1
            row["spread"] += c["spread"]
            row["slip"] += c["slip"]
            row["worse"] += 1 if c["slip"] > 0 else 0
            if c["lp"] is not None:
                row["hedged"] += 1
                row["lp"] += c["lp"]

        w(f"Trade costs {start:%d %b %Y} to {end:%d %b %Y}, account types: {', '.join(types)}, {len(logins)} account(s). In points; nothing was changed.")
        w(f"Trades (buy and sell deals): {trades:,}   carrying the market quote at that moment: {quoted:,} "
          f"({(100 * quoted / trades) if trades else 0:.0f}%)")
        if trades and not quoted:
            w("MT5 gave no market quote on these deals, so the real spread and slippage cannot be shown from them.")
        w("")
        w(f"{'Symbol':<14}{'Trades':>8}{'with quote':>12}{'avg spread':>12}{'avg slippage':>14}{'worse for client':>18}{'hedged':>8}{'avg vs LP':>11}")
        for symbol, row in sorted(per.items(), key=lambda kv: -kv[1]["deals"])[:max(opts["top"], 1)]:
            q, h = row["quoted"], row["hedged"]
            w(f"{symbol:<14}{row['deals']:>8,}{q:>12,}{(row['spread'] / q if q else 0):>12.1f}{(row['slip'] / q if q else 0):>14.2f}"
              f"{(100 * row['worse'] / q if q else 0):>17.0f}%{h:>8,}{(row['lp'] / h if h else 0):>11.2f}")
        if len(per) > opts["top"]:
            w(f"... and {len(per) - opts['top']} more symbol(s) (use --top {len(per)})")
        w("")
        w("avg spread: ask - bid at the moment of the deal.  avg slippage: executed price against that quote, positive = worse for the client.")
        w("avg vs LP: executed price against the liquidity provider's price on hedged (A-book) deals, positive = the broker kept it.")
        w("Nothing was changed.")
