"""Read-only report: who is checked by Sumsub and who by manual review, and who was approved by hand.

Nothing is changed or sent anywhere. The report names clients by their CRM ID only (no names, emails or documents), so the numbers can be
shared; use the ID in the CRM search (#42) to open a client.

    manage.py kyc_report
    manage.py kyc_report --list 200        # show up to 200 manually approved clients instead of the first 100
"""

from __future__ import annotations

from collections import Counter

from django.core.management.base import BaseCommand
from django.db.models import Exists, OuterRef

from clients.models import Client, KYCDocument, TradingAccount

KYC_LABELS = {"not_started": "not started", "pending": "waiting for review", "approved": "approved", "rejected": "rejected"}


def classify(client: Client) -> str:
    """How an approved client was approved: sumsub_auto, staff_after_sumsub, manual_staff, or system_no_reviewer."""
    green = client.sumsub_answer == "GREEN"
    if client.kyc_reviewed_by_id:
        return "staff_after_sumsub" if green else "manual_staff"
    return "sumsub_auto" if green else "system_no_reviewer"


class Command(BaseCommand):
    help = "Read-only: how many clients are on Sumsub and how many on manual review, and who was approved by hand."

    def add_arguments(self, parser):
        parser.add_argument("--list", type=int, default=100, help="how many manually approved clients to list (default 100)")

    def handle(self, *args, **opts):
        from clients import kyc_sumsub
        w = self.stdout.write
        clients = list(Client.objects.filter(user__is_staff=False).select_related("kyc_reviewed_by").annotate(
            has_docs=Exists(KYCDocument.objects.filter(client=OuterRef("pk"))),
            has_live=Exists(TradingAccount.objects.filter(client=OuterRef("pk"), kind="live", status="active"))).order_by("pk"))
        w(f"Sumsub switch: {'ON' if kyc_sumsub.is_on() else 'OFF'}   keys and level set in .env: {'yes' if not kyc_sumsub.problem() else 'NO - ' + kyc_sumsub.problem()}")
        w(f"Clients (staff logins left out): {len(clients)}")
        w("By KYC status: " + ", ".join(f"{KYC_LABELS.get(k, k)} {n}" for k, n in sorted(Counter(c.kyc_status for c in clients).items())))
        imported = [c for c in clients if c.imported_from_mt5]
        w(f"Created by the MT5 import, not by signing up: {len(imported)}")

        on = [c for c in clients if c.sumsub_applicant_id]
        manual = [c for c in clients if not c.sumsub_applicant_id]
        w("")
        w(f"ON SUMSUB (an applicant exists there): {len(on)}")
        for label, group in (("GREEN", [c for c in on if c.sumsub_answer == "GREEN"]), ("RED", [c for c in on if c.sumsub_answer == "RED"]),
                             ("no answer yet", [c for c in on if c.sumsub_answer not in ("GREEN", "RED")])):
            kinds = Counter(KYC_LABELS.get(c.kyc_status, c.kyc_status) for c in group)
            w(f"   Sumsub {label}: {len(group)}" + (f"  (CRM status: {', '.join(f'{k} {n}' for k, n in sorted(kinds.items()))})" if group else ""))
        w(f"ON MANUAL REVIEW (never sent to Sumsub): {len(manual)}")
        kinds = Counter(KYC_LABELS.get(c.kyc_status, c.kyc_status) for c in manual)
        w("   by KYC status: " + (", ".join(f"{k} {n}" for k, n in sorted(kinds.items())) or "none"))
        w(f"   uploaded documents: {sum(1 for c in manual if c.has_docs)}   no documents at all: {sum(1 for c in manual if not c.has_docs)}")

        approved = [c for c in clients if c.kyc_status == "approved"]
        how = {c.pk: classify(c) for c in approved}
        w("")
        w(f"APPROVED: {len(approved)}")
        w(f"   approved automatically by Sumsub GREEN: {sum(1 for v in how.values() if v == 'sumsub_auto')}")
        w(f"   approved by a staff member after Sumsub GREEN: {sum(1 for v in how.values() if v == 'staff_after_sumsub')}")
        manual_approved = [c for c in approved if how[c.pk] in ("manual_staff", "system_no_reviewer")]
        w(f"   approved WITHOUT a Sumsub GREEN (by hand or by the system): {len(manual_approved)}")
        w(f"       of them with a live account open now: {sum(1 for c in manual_approved if c.has_live)}")
        if manual_approved:
            w("   Manually approved clients (CRM ID | joined | approved | approved by | Sumsub | live account):")
            for c in manual_approved[:max(opts["list"], 0)]:
                who = c.kyc_reviewed_by.username if c.kyc_reviewed_by_id else "no reviewer on record"
                when = f"{c.kyc_reviewed_at:%d %b %Y}" if c.kyc_reviewed_at else "(no date)"
                sumsub = c.sumsub_answer or ("not on Sumsub" if not c.sumsub_applicant_id else "no answer")
                w(f"     {c.pk} | {c.created_at:%d %b %Y} | {when} | {who} | {sumsub} | {'yes' if c.has_live else 'no'}")
            if len(manual_approved) > opts["list"]:
                w(f"     ... and {len(manual_approved) - opts['list']} more (use --list {len(manual_approved)})")
        w("")
        w("Nothing was changed.")
