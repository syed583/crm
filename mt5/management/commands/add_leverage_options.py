"""Add the leverage values the MT5 server offers (1:1 to 1:5000) to the CRM's leverage list.

Preview first; nothing changes without --apply. A value already in the list keeps its on/off setting; new values are switched
on. The list is then shown from the smallest to the largest. Each account type still only offers up to its product's
"Highest leverage" (Settings > Products).

    manage.py add_leverage_options            # what would be added
    manage.py add_leverage_options --apply    # add them
"""

from django.core.management.base import BaseCommand

from mt5.models import MT5_LEVERAGES, LeverageOption


class Command(BaseCommand):
    help = "Add the MT5 leverage values (1:1 to 1:5000) to the leverage list. Preview unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="add the missing values")

    def handle(self, *args, **opts):
        have = {o.value: o for o in LeverageOption.objects.all()}
        missing = [v for v in MT5_LEVERAGES if v not in have]
        self.stdout.write("Already in the list: " + (", ".join(f"1:{v}{'' if have[v].active else ' (off)'}" for v in sorted(have)) or "none"))
        self.stdout.write("To add: " + (", ".join(f"1:{v}" for v in missing) or "none"))
        if not opts["apply"]:
            self.stdout.write("PREVIEW: nothing changed. Run again with --apply to add them.")
            return
        for v in missing:
            LeverageOption.objects.create(value=v, active=True, sort_order=v)
        for v, o in have.items():                 # smallest to largest, the order MT5 Manager uses too (reversed)
            if o.sort_order != v:
                LeverageOption.objects.filter(pk=o.pk).update(sort_order=v)
        self.stdout.write(f"Added {len(missing)} leverage value(s). The list now has {LeverageOption.objects.count()}, from 1:{min(MT5_LEVERAGES + list(have))} to 1:{max(MT5_LEVERAGES + list(have))}.")
