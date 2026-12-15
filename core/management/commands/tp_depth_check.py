"""manage.py tp_depth_check: look at a few recent deals and the market depth Trade Processor saved for their orders. Reads only.

For each deal it prints the platform's best bid and ask (what the client was quoted, markup included), the executing LP's best bid and ask
(raw), the two spreads, and MT5's own market bid and ask on the deal when the Manager API gives them. It shows whether the data a markup
figure needs exists at all. It prints prices, symbols and order numbers, never an account login, a password or a token.
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from portal import tp_api
from portal.bridge import BridgeError


def _fmt(value, digits=5):
    return "-" if value is None else f"{value:.{digits}f}"


class Command(BaseCommand):
    help = "Check that the bridge saved market depth for recent orders (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=3, help="how far back to look (1 to 48)")
        parser.add_argument("--count", type=int, default=6, help="how many deals to show (1 to 20)")
        parser.add_argument("--platform", default="", help="default TP_PLATFORM_NAME")

    def handle(self, *args, **options):
        if not 1 <= options["hours"] <= 48 or not 1 <= options["count"] <= 20:
            raise CommandError("--hours is 1 to 48 and --count is 1 to 20.")
        platform = options["platform"] or settings.TP_PLATFORM_NAME
        if not platform:
            raise CommandError("Say which platform: --platform \"MT5 Live\", or set TP_PLATFORM_NAME in .env.")
        end = timezone.now().replace(tzinfo=None, microsecond=0)
        start = end - timedelta(hours=options["hours"])
        try:
            deals = [d for d in tp_api.mt5_deals(platform, start, end) if d.get("Order") and d.get("Symbol")]
            if not deals:
                raise CommandError("The bridge gave no deals for these hours.")
            # a mix: the newest A-book deals first (BookType 2), then B-book ones (1)
            a_book = [d for d in deals if d.get("BookType") == 2][-(options["count"] // 2 + 1):]
            rest = options["count"] - len(a_book)
            others = [d for d in deals if d.get("BookType") != 2][-rest:] if rest > 0 else []
            sample = (a_book + others)[:options["count"]]
            reply = tp_api.depth_snapshots(platform, [d["Order"] for d in sample])
        except BridgeError as exc:
            raise CommandError(str(exc)) from None
        found = {str(f.get("orderId")): f for f in reply.get("found", []) if isinstance(f, dict)}
        missing = {str(f.get("orderId")): f.get("reason") for f in reply.get("notFound", []) if isinstance(f, dict)}
        mt5 = self._mt5_quotes(start, end, {d.get("Deal") for d in sample})
        self.stdout.write(f"{platform}, deals of the last {options['hours']} hours, UTC. {len(deals)} deals; looking at {len(sample)}.\n")
        for d in sample:
            order = str(d["Order"])
            book = {1: "B-book LP", 2: "A-book LP"}.get(d.get("BookType"), "book unknown")
            self.stdout.write(f"Order {order}  {d.get('Symbol')}  {'buy' if d.get('Action') == 0 else 'sell'}  {book}  LP: {d.get('LpName')}  deal price {_fmt(d.get('Price'))}")
            quote = mt5.get(d.get("Deal"))
            if quote:
                self.stdout.write(f"    MT5 deal record:   bid {_fmt(quote[0])}  ask {_fmt(quote[1])}  spread {_fmt(quote[1] - quote[0]) if quote[0] and quote[1] else '-'}")
            if order not in found:
                self.stdout.write(f"    no depth saved: {missing.get(order, 'not in the answer')}")
                continue
            for source in found[order].get("marketDepths", []):
                bid, ask = tp_api.best_prices(source)
                gap = f"{ask - bid:.5f}" if bid is not None and ask is not None else "-"
                mine = "   <- the LP this deal ran on" if source.get("sourceType") == "Lp" and source.get("source") == d.get("LpName") else ""
                self.stdout.write(f"    {str(source.get('sourceType')):8} {str(source.get('source')):18} {source.get('time')}  bid {_fmt(bid)}  ask {_fmt(ask)}  spread {gap}{mine}")
        self.stdout.write(f"\nOrders with depth saved: {len(found)} of {len(sample)}. Not found: " + (", ".join(f"{k} ({v})" for k, v in missing.items()) or "none"))

    def _mt5_quotes(self, start, end, tickets):
        """MT5's own market bid and ask on each deal, from the Manager API: {deal: (bid, ask)}. Empty when it cannot be read."""
        try:
            import calendar

            from mt5.manager_service import get_manager_service
            with get_manager_service() as svc:
                # MT5 times are on the server's clock, a few hours from UTC: look wider and keep only the deals asked for
                rows = svc.deals_in_group("*", calendar.timegm((start - timedelta(hours=5)).timetuple()), calendar.timegm((end + timedelta(hours=5)).timetuple()))
            return {d.ticket: (d.market_bid, d.market_ask) for d in rows if d.ticket in tickets}
        except Exception:        # a failed comparison must not stop the check
            return {}
