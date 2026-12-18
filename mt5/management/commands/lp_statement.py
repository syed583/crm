"""manage.py lp_statement --from 2026-12-14 --to 2026-12-17 [--fetch]

The LP statement on the command line: what we owe each LP and what it owes us, from the deals stored in the latest snapshot of those dates.
--fetch first takes a new snapshot (reads the deal history of every coverage account from MT5, read only: it needs the machine where MT5 can start).
Without --fetch nothing touches MT5 and the same dates always print the same figures. Passwords are never printed.
"""

from datetime import date

from django.core.management.base import BaseCommand, CommandError

from mt5 import coverage_eod, lp_statement


def _m(v):
    return "not available" if v is None else f"{v:,.2f}"


class Command(BaseCommand):
    help = "What we owe each LP and what it owes us for a range of server days (from stored deals)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", required=True, help="first server day, YYYY-MM-DD")
        parser.add_argument("--to", dest="end", required=True, help="last server day, YYYY-MM-DD")
        parser.add_argument("--fetch", action="store_true", help="take a new snapshot first (reads MT5, read only)")
        parser.add_argument("--samples", action="store_true", help="also print a few LP deals and a few client deals side by side (tickets, references, comments: no names, no passwords) to see how they can be matched")

    def handle(self, *args, **opts):
        w = self.stdout.write
        try:
            start, end = date.fromisoformat(opts["start"]), date.fromisoformat(opts["end"])
        except ValueError:
            raise CommandError("The dates are YYYY-MM-DD.") from None
        if start > end or (end - start).days >= lp_statement.MAX_DAYS:
            raise CommandError(f"--from must not be after --to, and at most {lp_statement.MAX_DAYS} days.")
        snap = lp_statement.take(start, end) if opts["fetch"] else lp_statement.latest(start, end)
        if snap is None:
            raise CommandError("No snapshot for these dates yet. Run again with --fetch on the machine where MT5 can start.")
        st = lp_statement.statement(snap)
        w(f"LP statement {st['window']}  (snapshot {snap.pk}, taken at {snap.taken_at:%Y-%m-%d %H:%M:%S})")
        for p in st["problems"]:
            w(f"PROBLEM: {p}")
        for lp in st["lps"]:
            w("")
            w(f"[{lp['n']}] {lp['name']}  login {lp['login']}")
            if not lp["ok"]:
                w(f"    NOT READ: {lp['error']}")
                continue
            if not lp["counted"]:
                w(f"    in {lp['currency']}: listed, not added to the totals")
            for line in lp["lines"]:
                w(f"    {line['label']:<22} {_m(line['amount']):>16}   {line['words']}")
            w(f"    check: rows minus stored deals = {lp['check']['difference']:,.2f}")
        g, c = st["grand"], st["check"]
        w("")
        w(f"ALL LPs: we owe {st['we_pay']:,.2f}; LPs owe us {st['they_pay']:,.2f}; net {g['net']:,.2f} "
          f"(trading {g['profit']:,.2f}, commission {g['commission']:,.2f}, swap {g['swap']:,.2f}, fees {g['fee']:,.2f})")
        w(f"CHECK: rows {c['lp_rows']:,.2f} | LP totals {c['lp_totals']:,.2f} | grand {c['grand']:,.2f} | stored deals {c['deals']:,.2f} | difference {c['difference']:,.2f}  {'OK' if c['ok'] else 'DOES NOT AGREE'}")
        m = st["match"]
        w(f"matched to a client deal: {m.get('matched', 0)} of {m.get('trades', 0)} trade deals. {m.get('note', '')}".rstrip())
        if opts["samples"]:
            self.samples(snap, start, end)
        try:
            old = coverage_eod.period_figures(start, end, ask_collector=True, saved_only=True)
        except Exception:
            old = None
        cmp = lp_statement.compare_old(st, old)
        w("")
        if not cmp["available"]:
            w(f"OLD PAGE: {cmp['why']}")
            return
        w(f"OLD PAGE net {cmp['old_total']:,.2f} | THIS STATEMENT net {cmp['new_total']:,.2f} | difference {cmp['difference']:,.2f}")
        for d in cmp["diffs"]:
            w(f"    differs: {d['name']} ({d['login']}) {d['what']}: old {_m(d['old'])}, new {_m(d['new'])}, difference {_m(d['difference'])}")
        if not cmp["diffs"]:
            w("    every account agrees with the old page")

    def samples(self, snap, start, end):
        """Why LP deals do or do not match client deals: how many carry a reference, and a few of each side."""
        w = self.stdout.write
        w("")
        w("MATCHING SAMPLES")
        lp = list(snap.deals.filter(deal_type__in=lp_statement.TRADES).order_by("coverage_n", "deal_time")[:4000])
        w(f"LP deals: {len(lp)} trade deals; {sum(1 for d in lp if d.external_id)} with an external id, {sum(1 for d in lp if d.comment)} with a comment, "
          f"{sum(1 for d in lp if d.position_id)} with a position id")
        seen = set()
        for d in lp:
            if d.coverage_n not in seen:
                seen.add(d.coverage_n)
                w(f"    LP {d.coverage_name}: ticket {d.ticket} position {d.position_id} external_id '{d.external_id}' comment '{d.comment}' {d.direction} {d.volume} {d.symbol} at {d.price} time {d.deal_time}")
        deals, note = lp_statement._read_client_deals(start, end)
        if deals is None:
            w(f"Client deals could not be read: {note}")
            return
        hedged = [c for c in deals if getattr(c, "external_id", "")]
        w(f"Client deals: {len(deals)} in these days; {len(hedged)} with an external id (LP reference), {sum(1 for c in deals if getattr(c, 'gateway', ''))} with a gateway name")
        for c in hedged[:5]:
            g = lambda name, default="": getattr(c, name, default)                # noqa: E731
            w(f"    client login {g('login')}: ticket {g('ticket')} position {g('position_id')} external_id '{g('external_id')}' gateway '{g('gateway')}' comment '{g('comment')}' "
              f"action {g('action')} {g('volume_lots')} {g('symbol')} at {g('price')} time {g('time')}")
        tp_rows, tp_note = lp_statement._read_tp_rows(start, end)
        if tp_rows is None:
            w(f"Trade Processor rows: {tp_note}")
        else:
            index = lp_statement._tp_index(tp_rows)
            found = sum(1 for d in lp if (d.external_id.strip().strip("{}") in index) or (d.comment.strip().strip("{}") in index))
            w(f"Trade Processor rows: {len(tp_rows)}; LP deals whose reference is found in one of them: {found} of {len(lp)}")
            names: dict = {}
            for r in tp_rows:
                names[(r.get("LPName"), r.get("BookType"))] = names.get((r.get("LPName"), r.get("BookType")), 0) + 1
            w("    TP rows by LP name and book type: " + "; ".join(f"{n} / book {b}: {c}" for (n, b), c in sorted(names.items(), key=lambda x: -x[1])))
            hedged_rows = [r for r in tp_rows if str(r.get("LPName") or "").lower() != "bbook"]
            for r in hedged_rows[:2]:
                w("    A-book TP row: " + ", ".join(f"{k}={str(v)[:40]}" for k, v in r.items()))
            by_price: dict = {}
            for r in hedged_rows:
                try:
                    by_price.setdefault(round(float(r.get("LPExecutionPrice")), 8), []).append(r)
                except (TypeError, ValueError):
                    pass
            same = [d for d in lp if round(d.price, 8) in by_price]
            one = [d for d in same if len(by_price[round(d.price, 8)]) == 1]
            w(f"    LP deals with a TP row at exactly the same LP price: {len(same)} of {len(lp)} (exactly one such row: {len(one)})")
        refs = {c.external_id for c in hedged}
        w(f"LP deals whose ticket / external id / comment is a client reference: {sum(1 for d in lp if str(d.ticket) in refs or d.external_id in refs or (d.comment and d.comment in refs))} of {len(lp)}")
