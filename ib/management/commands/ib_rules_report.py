"""Read-only: lists every IB rate rule that is broken right now. Changes nothing, and prints no names, only IB codes."""

from django.core.management.base import BaseCommand

from ib.rules import has_markup_columns, violations


class Command(BaseCommand):
    help = "List sub-IB rates above their parent's, and rebates above the company's markup per lot. Read-only."

    def handle(self, *args, **options):
        found = violations()
        self.stdout.write(f"Markup columns present: {'yes' if has_markup_columns() else 'no (run after the migration; the parent-rate rule is checked either way)'}")
        if not found:
            self.stdout.write("No broken rules found.")
            return
        for key, (excess, text) in sorted(found.items()):
            self.stdout.write(f"- {text} (over by {excess})")
        self.stdout.write(f"{len(found)} broken rule(s). Nothing was changed.")
