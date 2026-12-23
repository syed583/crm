"""Remove the TEST records made while testing (clients, IBs, rule, symbol group). Shows what it would remove; removes only with --yes.

Only things that are clearly test data are touched: a login whose email is test_...@example.invalid, a rule or symbol group whose name
starts with TEST_. If a test record has money, trades or commissions on it, it is left alone and reported.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import ProtectedError


class Command(BaseCommand):
    help = "List (and with --yes remove) the TEST clients, IBs, rules and symbol groups."

    def add_arguments(self, parser):
        parser.add_argument("--yes", action="store_true", help="really remove them (without it nothing is changed)")

    def handle(self, *args, yes=False, **opts):
        from ib.models import IBPlan, SymbolGroup
        users = list(get_user_model().objects.filter(email__istartswith="test_", email__iendswith="@example.invalid").order_by("-pk"))
        plans = list(IBPlan.objects.filter(name__startswith="TEST_"))
        groups = list(SymbolGroup.objects.filter(name__startswith="TEST_"))
        for u in users:
            self.stdout.write(f"login/client/IB: {u.get_full_name() or u.username} (id {u.pk})")
        for p in plans:
            self.stdout.write(f"rule: {p.name}")
        for g in groups:
            self.stdout.write(f"symbol group: {g.name}")
        if not (users or plans or groups):
            self.stdout.write("Nothing to remove.")
            return
        if not yes:
            self.stdout.write("Nothing removed yet. Run again with --yes to remove the items above.")
            return
        try:
            with transaction.atomic():
                for u in users:           # newest first, so a client goes before the IB above them
                    u.delete()
                for p in plans:
                    p.delete()
                for g in groups:
                    g.delete()
        except ProtectedError as exc:
            self.stdout.write(self.style.ERROR(f"Nothing was removed, because something real is attached: {exc.args[0]}"))
            return
        self.stdout.write(self.style.SUCCESS(f"Removed {len(users)} login(s), {len(plans)} rule(s), {len(groups)} symbol group(s)."))
