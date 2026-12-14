"""Show the spread and the slippage MT5 recorded on each trade, per symbol, and where the money is by book and by group. Read only.

Every deal carries the market bid and ask on the server at the moment it was executed, and, for a hedged (A-book) deal, the price the
liquidity provider gave. From that:

    spread           = ask - bid at the moment of the deal                    (in points: price units of the symbol's last digit)
    slippage         = executed price against the market quote at that moment (buy: price - ask, sell: bid - price;
                       positive = worse for the client)
    LP difference    = executed price against the liquidity provider's price   (buy: price - LP price, sell: LP price - price;
                       positive = the broker kept it, negative = the broker passed on an improvement)

It also prints the same two tables as the Trade costs page: "Where the money is, by book" (what MT5 itself booked on these deals, summed to
the cent, with the B-book broker's result) and "Group by group". Nothing is changed. Logins are never printed.

    manage.py check_trade_costs --from 2026-12-01 --to 2026-12-12
    manage.py check_trade_costs --from 2026-12-01 --to 2026-12-12 --type real_a --top 25
    manage.py check_trade_costs --from 2026-12-01 --to 2026-12-12 --group-contains MX          # every group whose name contains MX
    manage.py check_trade_costs --from 2026-12-01 --to 2026-12-12 --group "MX-B-01" --group "MX-B-02"     # exact group names
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timezone

from django.core.management.base import BaseCommand, CommandError

from mt5.tradecosts import BOOK_LABELS


def _ts(d: date, t: time) -> int:
    return calendar.timegm(datetime.combine(d, t, tzinfo=timezone.utc).utctimetuple())


class Command(BaseCommand):
    help = "Show the spread and slippage MT5 recorded on each trade, per symbol, and where the money is by book and group (read only)."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", required=True, help="first day, YYYY-MM-DD")
        parser.add_argument("--to", dest="end", required=True, help="last day, YYYY-MM-DD")
        parser.add_argument("--type", action="append", default=[], help="account type like the page (real, real_a, real_b, demo ...); default real")
        parser.add_argument("--top", type=int, default=15, help="how many symbols to list (most traded first)")
        parser.add_argument("--worst", type=int, default=10, help="how many of the worst fills to list (0 for none)")
        parser.add_argument("--group", action="append", default=[], help="only this group (exact name); repeat for several")
        parser.add_argument("--group-contains", dest="group_contains", action="append", default=[],
                            help="only the groups whose name contains this text (like typing it in the page's group box and ticking all shown)")
        parser.add_argument("--groups-top", type=int, default=30, help="how many groups to list in the group table (most deals first)")

    def handle(self, *args, **opts):
        from clients.views_staff import ACCOUNT_TYPES
        from portal.tradecosts import compute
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
        tokens = [g.strip() for g in opts["group"] if g.strip()] + ["~" + g.strip() for g in opts["group_contains"] if g.strip()]
        w = self.stdout.write
        data = compute(start, end, types, fresh=True, groups=tokens)                    # the page's own figures, read from MT5 now
        if data.get("error"):
            raise CommandError(f"MT5 could not be read: {data['error']}")
        if tokens and not data["selected"]:
            raise CommandError("No group matches " + ", ".join(opts["group"] + [f"*{g}*" for g in opts["group_contains"]])
                               + ". Use --group with the exact name, or --group-contains with part of it (case does not matter).")
        trades, quoted, trusted = data["trades"], data["quoted"], data["money_trusted"]
        w(f"Trade costs {start:%d %b %Y} to {end:%d %b %Y}, account types: {', '.join(types)}, {data['accounts']} account(s). In points; nothing was changed.")
        if tokens:
            names = data["selected"]
            w(f"Groups: {len(names)} chosen: " + ", ".join(names[:12]) + (f" ... and {len(names) - 12} more" if len(names) > 12 else ""))
        else:
            w("Groups: all")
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
        self._books(data, trusted)
        self._groups(data, trusted, max(opts["groups_top"], 1))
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

    def _books(self, data, trusted):
        """The page's 'Where the money is, by book': amounts MT5 booked on these deals, summed as they are (client's view: + is the client's gain)."""
        w = self.stdout.write
        books = [b for b in data["books"] if b["deals"] or b["accounts"]]
        if not books:
            return
        w("")
        w("Where the money is, by book. What MT5 booked on these deals, summed to the cent, from the clients' side (minus = the clients lost):")
        w(f"{'Book':<24}{'Accounts':>9}{'Deals':>8}{'Closing':>9}{'Trade profit':>15}{'Swap':>11}{'Commission':>12}{'Fees':>10}{'Net booked':>15}{'Kept vs LP':>12}{'Open now':>12}")
        for b in books:
            kept = f"{b['lp_usd']:>12,.2f}" if (trusted and b["hedged"]) else f"{'-':>12}"
            w(f"{b['label']:<24}{b['accounts']:>9,}{b['deals']:>8,}{b['closing']:>9,}{b['gross']:>15,.2f}{b['swap']:>11,.2f}{b['commission']:>12,.2f}"
              f"{b['fees']:>10,.2f}{b['net']:>15,.2f}{kept}{b['floating']:>12,.2f}")
        bb = next((b for b in books if b["book"] == "B"), None)
        if bb:
            w(f"B-book, the broker's result on these deals = minus the clients' net booked = {-bb['net']:,.2f}  "
              f"(trades closed in the dates and costs booked in them; open trades are in 'Open now', not here).")
        w("Kept vs LP: the markup over the liquidity provider's price on the hedged deals of that row (calculated, not booked by MT5); "
          "a dash means none of its deals were hedged.")

    def _groups(self, data, trusted, top):
        w = self.stdout.write
        groups = data["groups"]
        if not groups:
            return
        labels = {k: v for k, v in BOOK_LABELS}
        width = max([30] + [len(g["group"]) + 2 for g in groups[:top]])            # full names: cut ones can look like each other
        w("")
        w(f"Group by group ({len(groups)} group(s), most deals first):")
        w(f"{'Group':<{width}}{'Book':<12}{'Accounts':>9}{'Deals':>8}{'Trade profit':>15}{'Swap':>11}{'Commission':>12}{'Fees':>10}{'Net booked':>15}{'Kept vs LP':>12}{'Open now':>12}")
        for g in groups[:top]:
            kept = f"{g['lp_usd']:>12,.2f}" if (trusted and g["hedged"]) else f"{'-':>12}"
            book = labels.get(g["book"], g["book"] or "-").replace("-book", "")
            w(f"{g['group']:<{width}}{book[:11]:<12}{g['accounts']:>9,}{g['deals']:>8,}{g['gross']:>15,.2f}{g['swap']:>11,.2f}"
              f"{g['commission']:>12,.2f}{g['fees']:>10,.2f}{g['net']:>15,.2f}{kept}{g['floating']:>12,.2f}")
        if len(groups) > top:
            w(f"... and {len(groups) - top} more group(s) (use --groups-top {len(groups)})")
