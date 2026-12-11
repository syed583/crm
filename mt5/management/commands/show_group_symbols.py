"""Show how an MT5 group's symbol settings are laid out, read only: needed before giving an IB a markup per symbol family.

For each symbol setting (a path such as Forex\\* or Metals\\*) it prints the markup now and the families of the symbols it
covers. A setting that covers several families can only carry one markup for all of them; if those families should get
different markups, that setting must be split in MT5 Administrator first. Nothing is changed.

    manage.py show_group_symbols "real\\MX\\MX-A\\MX-STD-USD-A"
"""

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Show an MT5 group's symbol settings and the symbol families each one covers (read only)."

    def add_arguments(self, parser):
        parser.add_argument("group", help="the full MT5 group name")

    def handle(self, *args, **opts):
        from mt5.admin_service import get_admin_service
        from mt5.instruments import CATEGORIES
        from mt5.manager_service import ManagerServiceError
        from mt5.markup import families_of_entries
        labels = dict(CATEGORIES)
        try:
            with get_admin_service() as adm:
                entries = adm.symbol_entries(opts["group"])
                paths = adm.symbol_paths()
        except ManagerServiceError as exc:
            raise CommandError(f"MT5 could not be read: {exc}")
        if not entries:
            raise CommandError("That group is not on the server, or it has no symbol settings.")
        fams = families_of_entries(entries, paths)
        self.stdout.write(f"{opts['group']}: {len(entries)} symbol setting(s), {len(paths)} symbols on the server")
        mixed = 0
        for path, points in entries:
            f = sorted(fams[path])
            if len(f) > 1:
                mixed += 1
            names = ", ".join(labels.get(x, x) for x in f) or "no symbol"
            self.stdout.write(f"  {path} | markup now {points} | covers: {names}{'  <- several families' if len(f) > 1 else ''}")
        if mixed:
            self.stdout.write(f"{mixed} setting(s) cover several families: those families can only share one markup unless the setting is split in MT5 Administrator.")
        else:
            self.stdout.write("Every setting covers one family: a markup per family can be set on this group.")
        self.stdout.write("Nothing was changed.")
