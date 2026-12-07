"""python manage.py run_trading_jobs: refresh contest leaderboards, strategy stats and PAMM NAVs; settle fees with --settle-fees."""

from django.core.management.base import BaseCommand

from trading.models import Contest, PammFund
from trading.services import refresh_contest, refresh_strategy_stats, settle_fees, update_nav


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--settle-fees", action="store_true")

    def handle(self, *args, **opts):
        for c in Contest.objects.exclude(status="finished"):
            self.stdout.write(f"contest {c}: {refresh_contest(c)} entries refreshed")
        self.stdout.write(f"strategies refreshed: {refresh_strategy_stats()}")
        for f in PammFund.objects.filter(status="open"):
            self.stdout.write(f"PAMM {f.name}: NAV {update_nav(f):.4f}")
        from promotions.services import check_bonus_conditions
        b = check_bonus_conditions()
        self.stdout.write(f"bonuses: checked {b['checked']}, released {b['released']}, removed {b['removed']}")
        if opts["settle_fees"]:
            for s in settle_fees():
                self.stdout.write(f"fee {s.subscription}: net {s.net_profit} fee {s.fee} {'ok' if s.ok else s.error}")
