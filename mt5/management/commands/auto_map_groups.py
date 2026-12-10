"""Set up MT5 groups (live/demo, A/B book, product, leverage) from their name, then their accounts, then their symbols.
MT5 is only read. Preview first; nothing changes without --apply.

    manage.py auto_map_groups                 # every group on the server that is not set up yet
    manage.py auto_map_groups NAME ...        # only these groups
    manage.py auto_map_groups --apply         # save the choices (groups already set up are never changed)
    manage.py auto_map_groups --clear-weak    # list groups set up earlier on a symbol likeness under 30%; with --apply, clear them

Groups set up this way stay CLOSED for new accounts until the Owner opens them on the Group mapping page.
"""

from django.core.management.base import BaseCommand

from mt5.models import GroupMapping


class Command(BaseCommand):
    help = "Set up MT5 groups from their names. Shows the choices; saves them only with --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="save the choices")
        parser.add_argument("--all", action="store_true", help="(kept for older notes: every group not set up yet is the default)")
        parser.add_argument("--clear-weak", action="store_true", help="take the product back from matches under 30%% (with --apply)")
        parser.add_argument("names", nargs="*", help="only these group names")

    def handle(self, *args, **opts):
        from mt5.automap import Members, _learned, apply, choose_with_members, clear_weak, unmapped_present, weak_matches
        if opts["clear_weak"]:
            weak = weak_matches()
            for m in weak:
                self.stdout.write(f"{m.group.name} | {m.product} | {m.notes[:90]}")
            if opts["apply"]:
                self.stdout.write(f"Cleared the product of {clear_weak()} group(s); they stay live/demo and closed.")
            else:
                self.stdout.write(f"PREVIEW: {len(weak)} group(s) would lose their product. Run again with --clear-weak --apply.")
            return
        from mt5.manager_service import get_manager_service
        names = opts["names"] or unmapped_present()
        if not names:
            self.stdout.write("Every group is set up.")
            return
        votes, lev = _learned()
        saved = left = 0
        with get_manager_service() as svc:
            members = Members(svc)
            for name in names:
                c = choose_with_members(name, members, votes, lev)
                if c.kind in ("live", "demo"):
                    self.stdout.write(c.line())
                    left += 0 if c.product else 1
                if opts["apply"] and apply(c):
                    saved += 1
        client_groups = sum(1 for n in names if GroupMapping.suggest_kind(n) in ("live", "demo"))
        if opts["apply"]:
            self.stdout.write(f"Saved {saved} group(s) ({client_groups} client groups shown above); {left} could not be decided yet. All stay closed for new accounts.")
        else:
            self.stdout.write(f"PREVIEW: nothing saved. {client_groups} client group(s); {left} could not be decided yet. Run again with --apply to save.")
