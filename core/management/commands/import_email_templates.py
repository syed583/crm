"""Read the old CRM's email templates from JSON files and add them to the CRM. Nothing is sent.

    python manage.py import_email_templates path/to/file.json        # or a folder of .json files
    python manage.py import_email_templates path --dry-run           # only say what would happen
"""

from django.core.management.base import BaseCommand, CommandError

from core import email_templates


class Command(BaseCommand):
    help = "Import email templates from JSON files (names, subjects and text are kept as they are)."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, path, dry_run=False, **opts):
        from pathlib import Path
        if not Path(path).exists():
            raise CommandError("That file or folder does not exist.")
        r = email_templates.import_templates(path, dry_run=dry_run)
        prefix = "Would add" if dry_run else "Added"
        self.stdout.write(f"{prefix} {len(r['added'])}: {', '.join(r['added']) or '-'}")
        self.stdout.write(f"{'Would update' if dry_run else 'Updated'} {len(r['updated'])}: {', '.join(r['updated']) or '-'}")
        for line in r["problems"]:
            self.stdout.write(self.style.WARNING("Could not map: " + line))
