"""Lock (encrypt) private files that were uploaded before encryption was switched on. Safe to run more than once.

    manage.py encrypt_uploads            # show how many files would be locked, change nothing
    manage.py encrypt_uploads --apply    # lock them

Take a backup of the media folder and keep CRM_FIELD_KEY safe first: without that key the files cannot be read again.
"""

from django.core.management.base import BaseCommand

from core.private_storage import is_locked, lock


class Command(BaseCommand):
    help = "Encrypt private uploads (KYC, company papers, partner proofs) that are still stored in plain form."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="really lock the files (without it nothing changes)")

    def handle(self, *args, apply=False, **opts):
        from clients.models import ClientFile, CompanyPerson, KYCDocument
        from ib.models import IBProof
        plain = locked = missing = 0
        for model, field in ((KYCDocument, "file"), (CompanyPerson, "id_document"), (ClientFile, "file"), (IBProof, "file")):
            for row in model.objects.exclude(**{field: ""}).iterator():
                f = getattr(row, field)
                try:
                    path = f.storage.path(f.name)
                    with open(path, "rb") as h:
                        data = h.read()
                except OSError:
                    missing += 1
                    continue
                if is_locked(data):
                    locked += 1
                    continue
                plain += 1
                if apply:
                    with open(path, "wb") as h:
                        h.write(lock(data))
        verb = "locked now" if apply else "would be locked (run again with --apply)"
        self.stdout.write(f"{plain} file(s) {verb}; {locked} already locked; {missing} missing on disk.")
