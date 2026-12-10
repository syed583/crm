"""Open a demo group for new accounts, so clients can open a demo account from their portal.

Only the CRM's Group mapping is changed (the "open for new accounts" box). MT5 is not touched. Preview first; nothing changes
without --apply.

    manage.py open_demo_groups                  # list the demo groups and show which ones would be opened
    manage.py open_demo_groups --apply          # open them
    manage.py open_demo_groups --group NAME     # choose the demo group yourself (with --apply to open it)

The choice: for each product that has a live group open for new accounts, the demo group of the same product with the most
accounts. If no demo group has such a product, the demo group with a product and the most accounts.
Only demo groups on the server whose accounts can log in are considered.
"""

from django.core.management.base import BaseCommand, CommandError

from clients.models import NO_CONNECTION_FLAG_VALUES, active_leverages, log, openable_mappings
from mt5.models import GroupMapping


def demo_candidates():
    return (GroupMapping.objects.filter(kind="demo", group__present_in_last_import=True)
            .exclude(group__permissions_flags__in=NO_CONNECTION_FLAG_VALUES)
            .select_related("group", "product", "default_leverage")
            .order_by("-group__account_count", "group__name"))


def choose() -> list:
    """The demo groups to open, as described above."""
    candidates = [m for m in demo_candidates() if not m.open_for_new_accounts]
    live_products = []
    for m in openable_mappings("live"):
        if m.product_id and m.product_id not in live_products:
            live_products.append(m.product_id)
    chosen = []
    for pid in live_products:
        same = [m for m in candidates if m.product_id == pid]
        if same:
            chosen.append(same[0])
    if not chosen:
        with_product = [m for m in candidates if m.product_id]
        if with_product:
            chosen.append(with_product[0])
    return chosen


class Command(BaseCommand):
    help = "Open a demo group for new accounts. Shows the choice; saves it only with --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="open the chosen demo group(s)")
        parser.add_argument("--group", default="", help="the full MT5 name of the demo group to open instead of the automatic choice")

    def handle(self, *args, **opts):
        def line(m):
            lev = f"1:{m.default_leverage.value}" if m.default_leverage else "group default"
            return (f"{m.group.name} | product {m.product or 'none'} | leverage {lev} | {m.group.account_count} account(s) | "
                    f"{'OPEN' if m.open_for_new_accounts else 'closed'}")

        all_demo = list(demo_candidates())
        self.stdout.write(f"Demo groups on the server whose accounts can log in: {len(all_demo)}")
        for m in all_demo:
            self.stdout.write("  " + line(m))
        from clients import demo_cleanup
        self.stdout.write(f"When a client opens a live account, their demo account: {dict(demo_cleanup.MODES)[demo_cleanup.mode()]} (Settings > General)")
        already = list(openable_mappings("demo"))
        if not active_leverages().exists():
            self.stdout.write("No leverage option is active: turn one on in Settings > Leverage, or no account can be opened.")
        if opts["group"]:
            m = next((x for x in all_demo if x.group.name == opts["group"]), None)
            if m is None:
                raise CommandError("That name is not a demo group on the server whose accounts can log in (see the list above).")
            chosen = [] if m.open_for_new_accounts else [m]
        elif already:
            self.stdout.write(f"Already open for new demo accounts: {', '.join(x.group.name for x in already)}. Nothing to do.")
            return
        else:
            chosen = choose()
        if not chosen:
            self.stdout.write("Nothing to open: no demo group with a product was found. Give one with --group NAME.")
            return
        for m in chosen:
            self.stdout.write("Would open: " + line(m) if not opts["apply"] else "Opening: " + line(m))
        if not opts["apply"]:
            self.stdout.write("PREVIEW: nothing saved. Run again with --apply to open the group(s) above for new demo accounts.")
            return
        for m in chosen:
            m.open_for_new_accounts = True
            m.save(update_fields=["open_for_new_accounts"])
            log("group_mapping_open_demo", detail=f"{m.group.name} opened for new demo accounts (open_demo_groups)")
        self.stdout.write(f"Opened {len(chosen)} demo group(s). Clients can now open a demo account. MT5 was not changed.")
