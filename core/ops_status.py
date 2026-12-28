"""What is switched on, for the Database admin start page: payments (each gateway) and the Sumsub identity check. Read only; it changes nothing."""
from __future__ import annotations


def ops_status() -> dict:
    from clients import kyc_sumsub
    from clients.models import Client
    from . import gateways
    rows = []
    for gw in gateways.GATEWAYS:
        why = gateways.problem(gw)
        on = gateways.is_on(gw.key)
        state = "ON" if on and not why else ("ON, NOT READY" if on else "OFF")
        rows.append({"name": f"{gw.name} {gw.country} ({gw.currency})", "state": state, "ok": state == "ON", "warn": state == "ON, NOT READY",
                     "why": why if state != "ON" else ""})
    sumsub_why = kyc_sumsub.problem()
    sumsub_state = "ON" if kyc_sumsub.enabled() else ("ON, NOT READY" if kyc_sumsub.is_on() else "OFF")
    return {
        "gateways": rows,
        "payments_on": sum(1 for r in rows if r["ok"]),
        "payments_total": len(rows),
        "sumsub": {"state": sumsub_state, "ok": sumsub_state == "ON", "warn": sumsub_state == "ON, NOT READY", "why": sumsub_why if sumsub_state != "ON" else "",
                   "red": Client.objects.filter(sumsub_answer="RED").exclude(kyc_status=Client.KYC.APPROVED).count(),
                   "waiting": Client.objects.filter(kyc_status=Client.KYC.PENDING).count()},
    }
