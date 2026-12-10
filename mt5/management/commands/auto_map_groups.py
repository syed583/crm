"""Set up MT5 groups from their names (live/demo, A/B book, product, leverage). Preview first; nothing changes without --apply.

    manage.py auto_map_groups                 # the new groups found by the daily check that are not set up yet
    manage.py auto_map_groups --all           # every group on the server that is not set up yet
    manage.py auto_map_groups --apply         # save the choices (groups already set up are never changed)

Groups set up this way stay CLOSED for new accounts until the Owner opens them on the Group mapping page.
"""

from django.core.management.base import BaseCommand

from mt5.automap import _learned, apply, choose, unmapped_present
from mt5.sync import new_groups_waiting


class Command(BaseCommand):
    help = "Set up MT5 groups from their names. Shows the choices; saves them only with --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="save the choices")
        parser.add_argument("--all", action="store_true", help="every group not set up yet, not only the new ones")
        parser.add_argument("names", nargs="*", help="only these group names")

    def handle(self, *args, **opts):
        names = opts["names"] or (unmapped_present() if opts["all"] else new_groups_waiting())
        if not names:
            self.stdout.write("No groups waiting to be set up.")
            return
        votes, lev = _learned()
        saved = left = 0
        for name in names:
            c = choose(name, votes, lev)
            self.stdout.write(c.line())
            if not c.product and c.kind in ("live", "demo"):
                left += 1
            if opts["apply"] and apply(c):
                saved += 1
        if opts["apply"]:
            self.stdout.write(f"Saved {saved} group(s); {left} need the Owner to choose the product. All stay closed for new accounts.")
        else:
            self.stdout.write(f"PREVIEW: nothing saved. {left} group(s) need the Owner to choose the product. Run again with --apply to save.")
