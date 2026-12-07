"""python manage.py run_bonus_checks: count closed lots per credit award, release credit that met its condition, remove expired credit."""

from django.core.management.base import BaseCommand

from promotions.services import check_bonus_conditions


class Command(BaseCommand):
    def handle(self, *args, **opts):
        r = check_bonus_conditions()
        self.stdout.write(f"checked {r['checked']}, released {r['released']}, removed {r['removed']}" + (f", error: {r['error']}" if r["error"] else ""))
