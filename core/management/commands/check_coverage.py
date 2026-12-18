"""manage.py check_coverage: what does the trade bridge tell about the COVERAGE platform (the LP side)? Reads only; see portal/tp_api.py.

    manage.py check_coverage --from 2026-12-14 --to 2026-12-16        UTC days, both included
    manage.py check_coverage --platform "Coverage Platform"

It asks the bridge for the coverage platform's users and deals and prints the NAMES of the fields it answers with, how many rows came, and the sums of
every money field it finds (profit, swap, commission, fee, volume ...), in total and for each account (login only, no names, no passwords).
Nothing is written. The token is never printed.
"""

from datetime import date, datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError

from portal import tp_api
from portal.bridge import PLATFORM_TYPES, BridgeError

MONEY_WORDS = ("profit", "swap", "commission", "fee", "volume", "balance", "equity", "credit", "margin", "markup", "storage")
LOGIN_WORDS = ("login", "account")


def field_names(rows: list[dict]) -> list[str]:
    names: dict[str, None] = {}
    for r in rows:
        for k in r:
            names.setdefault(k, None)
    return list(names)


def money_fields(rows: list[dict]) -> list[str]:
    return [k for k in field_names(rows) if any(w in k.lower() for w in MONEY_WORDS)
            and any(isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool) for r in rows)]


def login_field(rows: list[dict]) -> str:
    for k in field_names(rows):
        if k.lower() in ("login", "accountlogin", "account", "accountid"):
            return k
    return next((k for k in field_names(rows) if any(w in k.lower() for w in LOGIN_WORDS)), "")


def sums(rows: list[dict]) -> dict:
    """{"total": {field: sum}, "by_login": {login: {field: sum}}} over the numeric money fields."""
    fields, who = money_fields(rows), login_field(rows)
    total = {f: 0.0 for f in fields}
    by_login: dict = {}
    for r in rows:
        mine = by_login.setdefault(r.get(who), {f: 0.0 for f in fields}) if who else None
        for f in fields:
            v = r.get(f)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                total[f] += v
                if mine is not None:
                    mine[f] += v
    return {"total": {k: round(v, 2) for k, v in total.items()}, "by_login": {k: {f: round(v, 2) for f, v in m.items()} for k, m in by_login.items()}}


class Command(BaseCommand):
    help = "Show what the trade bridge gives for the coverage (LP) platform (reads only)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", required=True, help="first day, YYYY-MM-DD (UTC)")
        parser.add_argument("--to", dest="end", required=True, help="last day, YYYY-MM-DD (UTC, included)")
        parser.add_argument("--platform", default="", help="platform name; default: the one the bridge lists as MT5 coverage")

    def handle(self, *args, **opts):
        try:
            first, last = date.fromisoformat(opts["start"]), date.fromisoformat(opts["end"])
        except ValueError:
            raise CommandError("Dates are YYYY-MM-DD.") from None
        if last < first or (last - first).days > 30:
            raise CommandError("--to must be on or after --from, at most 31 days.")
        start, end = datetime.combine(first, time.min), datetime.combine(last + timedelta(days=1), time.min)
        w = self.stdout.write
        try:
            found = tp_api.platforms()
            platform = opts["platform"] or next((p.get("Name") for p in found if PLATFORM_TYPES.get(p.get("Type"), "") == "MT5 coverage"), "")
            if not platform:
                raise CommandError("No coverage platform on the bridge. Say its name with --platform.")
            w(f"Platform: {platform}   {first} to {last} UTC. Read only.")
            for title, rows in (("USERS (GetUsers)", self._try(lambda: tp_api.mt5_users(platform))),
                                ("DEALS (GetDealsData)", self._try(lambda: tp_api.in_days(lambda a, b: tp_api.mt5_deals(platform, a, b), start, end))),
                                ("LP EXECUTIONS (GetDeals)", self._try(lambda: tp_api.in_days(lambda a, b: tp_api.deals(platform, a, b), start, end)))):
                w("")
                w(f"{title}")
                if isinstance(rows, str):
                    w(f"   not answered: {rows}")
                    continue
                w(f"   rows: {len(rows)}")
                w(f"   fields: {', '.join(field_names(rows)) or 'none'}")
                if not rows:
                    continue
                s = sums(rows)
                w("   totals: " + (", ".join(f"{k} {v:,.2f}" for k, v in s["total"].items()) or "no money fields"))
                if login_field(rows):
                    w(f"   accounts in the rows: {len(s['by_login'])}")
                    for login, m in sorted(s["by_login"].items(), key=lambda kv: str(kv[0]))[:15]:
                        w(f"      {login}: " + ", ".join(f"{k} {v:,.2f}" for k, v in m.items()))
        except BridgeError as exc:
            raise CommandError(str(exc)) from None
        w("")
        w("Send this whole output back.")

    @staticmethod
    def _try(fetch):
        try:
            return fetch()
        except BridgeError as exc:
            return str(exc)
