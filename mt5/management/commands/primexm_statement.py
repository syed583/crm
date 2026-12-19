"""manage.py primexm_statement FILE --from 2026-09-01 --to 2026-12-18 --opening 49886.56 --funded-through 2026-11-11 [--portal-closing 43237.41] [--expected-closing 43237.42] [--out DIR]

The statement of one PrimeXM account from its wallet export (CSV). Read only: the command reads the file and writes two CSV files and a text report into --out. Nothing is sent to
PrimeXM and nothing is written to the CRM database."""

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from mt5 import primexm_statement as ps


def _d(text, name):
    try:
        return Decimal(str(text).replace(",", ""))
    except InvalidOperation:
        raise CommandError(f"{name} must be a number") from None


class Command(BaseCommand):
    help = "PrimeXM statement of one account from its wallet export: opening entered by the user, daily rows, reconciliation, flags (reads a file only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--from", dest="start", required=True)
        parser.add_argument("--to", dest="end", required=True)
        parser.add_argument("--opening", required=True, help="the opening balance on the --from date, entered by the user")
        parser.add_argument("--funded-through", dest="funded", required=True, help="deposits up to this day are already in the opening (not counted again)")
        parser.add_argument("--portal-closing", dest="portal", default="", help="the closing balance the PrimeXM portal shows on the --to day")
        parser.add_argument("--expected-closing", dest="expected", default="", help="the closing balance you expect (a difference is shown, not hidden)")
        parser.add_argument("--unverified-opening", dest="unverified", default="", help="an earlier opening somebody gave (shown as user-stated, not verified; never used)")
        parser.add_argument("--out", default="", help="a folder for primexm_daily.csv, primexm_detail.csv and primexm_statement.txt")

    def handle(self, *args, **o):
        w = self.stdout.write
        try:
            start, end, funded = date.fromisoformat(o["start"]), date.fromisoformat(o["end"]), date.fromisoformat(o["funded"])
        except ValueError:
            raise CommandError("dates are YYYY-MM-DD") from None
        try:
            rows = ps.parse_export(o["file"])
        except (OSError, ValueError) as e:
            raise CommandError(f"the export could not be read: {e}") from None
        label = f"Opening as of {start:%-d %b %Y} (entered by user; funded on {funded:%-d %b %Y} per PrimeXM history)".replace("%-d", str(start.day)) if False else \
            f"Opening as of {start.day} {start:%b %Y} (entered by user; funded on {funded.day} {funded:%b %Y} per PrimeXM history)"
        st = ps.build(rows, start, end, _d(o["opening"], "opening"), funded, label, _d(o["portal"], "portal-closing") if o["portal"] else None,
                      _d(o["expected"], "expected-closing") if o["expected"] else None,
                      unverified_opening=_d(o["unverified"], "unverified-opening") if o["unverified"] else None)
        t, c = st["totals"], st["checks"]
        w(f"PrimeXM statement, account {', '.join(st['accounts'])} ({', '.join(st['currencies'])}), {start} to {end} (days are UTC)")
        w(f"Source: {st['rows']} rows, {st['first_row']:%Y-%m-%d %H:%M} to {st['last_row']:%Y-%m-%d %H:%M} UTC")
        w("Totals of the source rows: " + ", ".join(f"{ps.KIND_LABEL[k]} {ps.cents(t[k]):,.2f}" for k in ps.KINDS if t[k] or k in ("pnl", "commission", "swap")))
        w("")
        w(label + f": {ps.cents(st['opening']):,.2f}")
        if st["gap"]:
            g = st["gap"]
            w(f"{g['from']} to {g['to']}: {ps.NOT_IN_HISTORY}")
        w(f"Included in opening (shown, not counted): {ps.cents(t['deposit_in_opening']):,.2f}")
        w(f"+ trade profit/loss {ps.cents(t['pnl']):,.2f}  + commission {ps.cents(t['commission']):,.2f}  + swap {ps.cents(t['swap']):,.2f}  + PnL compensation {ps.cents(t['compensation']):,.2f}"
          f"  + deposits {ps.cents(t['deposit']):,.2f}  + other {ps.cents(t['other']):,.2f}")
        w(f"= closing on {end}: {ps.cents(st['closing']):,.2f}  (exact {st['closing']:.6f})")
        if "vs_portal" in c:
            w(f"Portal closing {c['portal_closing']:,.2f}: difference {c['vs_portal_rounded']:,.2f} rounded, {c['vs_portal']:.6f} exact: " + ("OK" if c["ok"] else "STOP: more than 0.05"))
        if "vs_expected" in c:
            w(f"Expected closing {c['expected_closing']:,.2f}: difference {c['vs_expected']:,.2f}")
        w(f"Wallet balances in the file vs the statement, every day: largest difference {st['max_wallet_gap']:.6f}")
        for label_, day in (("First day", st["days"][0]), ("Last day", st["days"][-1])):
            w(f"{label_} {day['date']}: opening {ps.cents(day['opening']):,.2f}, trade P&L {ps.cents(day['pnl']):,.2f}, commission {ps.cents(day['commission']):,.2f}, swap {ps.cents(day['swap']):,.2f},"
              f" compensation {ps.cents(day['compensation']):,.2f}, closing {ps.cents(day['closing']):,.2f} ({len(day['rows'])} rows)")
        w("")
        w("FLAGS")
        for f in ps.flags(st):
            w(" - " + f)
        if o["out"]:
            out = Path(o["out"])
            out.mkdir(parents=True, exist_ok=True)
            ps.write_csv(out / "primexm_daily.csv", ps.DAILY_COLUMNS, ps.daily_rows(st))
            ps.write_csv(out / "primexm_detail.csv", ps.DETAIL_COLUMNS, ps.detail_rows(st))
            w(f"Written: {out / 'primexm_daily.csv'}, {out / 'primexm_detail.csv'}")
        if "ok" in c and not c["ok"]:
            raise CommandError("the closing differs from the portal by more than 0.05: stopped, nothing is final")
