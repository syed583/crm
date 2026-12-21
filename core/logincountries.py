"""Where the logins come from: the AuditLog rows of logins (and wrong passwords), added up by the country of the IP address. The country is looked up on this server
(core/ipcountry.py), no address leaves it. Figures only: no name, e-mail or password."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count, Max
from django.utils import timezone

from . import ipcountry

SUCCESS = ("client_login", "staff_login")
FAILED = ("login_failed", "twofactor_failed")
PERIODS = {"7": 7, "30": 30, "90": 90, "365": 365}


def summarise(days: int, now=None) -> dict:
    """{"rows": [{code, name, flag, logins, staff, clients, failed, ips, accounts, last}], "totals", "since"}: one row per country, the busiest first.
    "LAN" (the office network) and an address no country is known for are kept apart in totals, not drawn on the map."""
    from clients.models import AuditLog
    since = (now or timezone.now()) - timedelta(days=days)
    grouped = (AuditLog.objects.filter(action__in=SUCCESS + FAILED, at__gte=since)
               .values("ip", "action").annotate(n=Count("id"), clients=Count("client_id", distinct=True), staff=Count("actor_id", distinct=True), last=Max("at")))
    by: dict[str, dict] = {}
    unknown = lan = 0
    for g in grouped:
        code = ipcountry.country_code(g["ip"])
        if code == "LAN":
            lan += g["n"]
            continue
        if not code:
            unknown += g["n"]
            continue
        row = by.setdefault(code, {"code": code, "name": ipcountry.country_name(code), "flag": ipcountry.flag(code), "logins": 0, "staff": 0, "clients": 0, "failed": 0,
                                   "ips": set(), "accounts": 0, "last": None})
        if g["action"] == "client_login":
            row["clients"] += g["n"]
            row["logins"] += g["n"]
        elif g["action"] == "staff_login":
            row["staff"] += g["n"]
            row["logins"] += g["n"]
        else:
            row["failed"] += g["n"]
        row["ips"].add(g["ip"])
        row["accounts"] += g["clients"] + g["staff"] if g["action"] in SUCCESS else 0
        if g["last"] and (row["last"] is None or g["last"] > row["last"]):
            row["last"] = g["last"]
    rows = sorted(({**r, "ips": len(r["ips"])} for r in by.values()), key=lambda r: (-r["logins"], -r["failed"], r["code"]))
    totals = {"countries": len(rows), "logins": sum(r["logins"] for r in rows), "failed": sum(r["failed"] for r in rows), "unknown": unknown, "lan": lan}
    return {"rows": rows, "totals": totals, "since": since, "days": days}
