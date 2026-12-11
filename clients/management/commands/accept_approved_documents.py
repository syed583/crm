"""Clients whose KYC was approved before documents were accepted with the approval: their documents still say Pending.

Preview first; nothing changes without --apply. Only documents still pending and uploaded before the client's approval are
accepted. Rejected documents, and documents uploaded after the approval, are not touched. Prints counts only.

    manage.py accept_approved_documents            # how many clients and documents would change
    manage.py accept_approved_documents --apply    # accept them
"""

from django.core.management.base import BaseCommand
from django.db.models import F, Q

from clients.models import Client, KYCDocument
from clients.services import accept_documents_with_approval


class Command(BaseCommand):
    help = "Accept the still-pending documents of clients whose KYC is already approved. Preview unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="accept the documents")

    def handle(self, *args, **opts):
        docs = KYCDocument.objects.filter(status=KYCDocument.Status.PENDING, client__kyc_status=Client.KYC.APPROVED).filter(
            Q(client__kyc_reviewed_at__isnull=True) | Q(uploaded_at__lte=F("client__kyc_reviewed_at")))
        later = KYCDocument.objects.filter(status=KYCDocument.Status.PENDING, client__kyc_status=Client.KYC.APPROVED,
                                           uploaded_at__gt=F("client__kyc_reviewed_at")).count()
        clients = list(Client.objects.filter(pk__in=docs.values("client_id").distinct()))
        self.stdout.write(f"Approved clients with documents still pending: {len(clients)}; documents: {docs.count()}.")
        self.stdout.write(f"Documents uploaded after the approval (left pending for review): {later}.")
        if not opts["apply"]:
            self.stdout.write("PREVIEW: nothing changed. Run again with --apply to accept them.")
            return
        total = sum(accept_documents_with_approval(c) for c in clients)
        self.stdout.write(f"Accepted {total} document(s) of {len(clients)} client(s). Rejected documents were not touched.")
