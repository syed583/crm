"""python manage.py run_jobs [--every SECONDS]

Does the automatic work: record partner earnings and pay them, release or expire bonus credit, collect copy-trading
fees when due, and update
competitions (paying prizes when they finish). With --every it repeats until stopped.
"""

import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from ib.services import run_commissions
from promotions.services import check_bonus_conditions
from trading.models import Contest
from trading.services import refresh_contest, settle_fees


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--every", type=int, default=0, help="repeat after this many seconds (at least 60)")

    def once(self):
        stamp = timezone.localtime().strftime("%d %b %H:%M:%S")
        for name, job in (("partners", self.partners), ("bonuses", self.bonuses), ("copy fees", self.copy_fees), ("competitions", self.competitions)):
            try:
                self.stdout.write(f"{stamp} {name}: {job()}")
            except Exception as exc:  # one failing job must not stop the others or the loop
                self.stderr.write(f"{stamp} {name} failed: {type(exc).__name__}: {exc}")

    def partners(self):
        r = run_commissions(days=2, payout=True)
        return f"{r['commissions']} new earning(s), {len(r['payouts'])} payout line(s)" + (f", error: {r['error']}" if r["error"] else "")

    def bonuses(self):
        r = check_bonus_conditions()
        return f"checked {r['checked']}, released {r['released']}, removed {r['removed']}" + (f", error: {r['error']}" if r["error"] else "")

    def copy_fees(self):
        res = settle_fees(due_only=True)
        problems = [s for s in res if s.error]
        return f"{len(res)} due, collected {sum(s.fee for s in res if s.ok)}" + (f", {len(problems)} problem(s)" if problems else "")

    def competitions(self):
        todo = [c for c in Contest.objects.exclude(status="draft") if c.status != "finished" or (c.auto_pay_prizes and c.prize_list and not c.prizes_paid_at)]
        for contest in todo:
            refresh_contest(contest)
        return f"{len(todo)} updated"

    def handle(self, *args, **opts):
        every = opts["every"]
        self.once()
        while every:
            time.sleep(max(every, 60))
            self.once()
