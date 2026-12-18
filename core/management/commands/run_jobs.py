"""python manage.py run_jobs [--every SECONDS]

Does the automatic work: read the MT5 group list once a day and every account's balance and P/L on every run (at most once a minute)
(read only), record partner earnings and pay them, release or expire bonus credit, collect copy-trading
fees when due, and update
competitions (paying prizes when they finish). With --every it repeats until stopped.
The development server does this by itself (core/scheduler.py).
"""

import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from clients import statements
from core import telegram
from core.models import Setting
from ib.services import run_commissions
from portal import team_report
from promotions.services import check_bonus_conditions
from trading.models import Contest
from trading.services import refresh_contest, settle_fees


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--every", type=int, default=0, help="repeat after this many seconds (at least 60)")

    def once(self):
        stamp = timezone.localtime().strftime("%d %b %H:%M:%S")
        Setting.set("jobs_started_at", str(int(time.time())))
        report = []
        for name, job in (("Sumsub answers", self.sumsub_answers), ("MT5 groups", self.mt5_groups), ("MT5 balances", self.mt5_balances), ("LP coverage", self.lp_coverage), ("partners", self.partners), ("IB spreads", self.ib_spreads), ("bonuses", self.bonuses), ("copy fees", self.copy_fees), ("competitions", self.competitions), ("email statements", self.email_statements), ("team report", self.team_report), ("Telegram", self.telegram_alerts)):
            try:
                report.append(f"{stamp} {name}: {job()}")
                self.stdout.write(report[-1])
            except Exception as exc:  # one failing job must not stop the others or the loop
                report.append(f"{stamp} {name} failed: {type(exc).__name__}: {exc}")
                self.stderr.write(report[-1])
        Setting.set("jobs_report", "\n".join(report)[:2000])

    def sumsub_answers(self):
        from clients import kyc_sumsub
        return kyc_sumsub.refresh_waiting()    # clients who started on Sumsub and have no answer yet: GREEN approves by itself

    def mt5_groups(self):
        from mt5.sync import sync_groups
        return sync_groups()          # once a day: new MT5 groups are added closed; existing settings are kept

    def mt5_balances(self):
        from mt5.sync import sync_accounts
        return sync_accounts()        # on every run: balance, equity, credit and floating P/L, read only

    def lp_coverage(self):
        from mt5 import coverage_eod
        return coverage_eod.take_snapshots()      # a reading of every LP coverage account, read only, so a past day has its end-of-day figures

    def partners(self):
        r = run_commissions(days=2, payout=True)
        return f"{r['commissions']} new earning(s), {len(r['payouts'])} payout line(s)" + (f", error: {r['error']}" if r["error"] else "")

    def ib_spreads(self):
        from ib.services import apply_all_spreads
        return apply_all_spreads()    # accounts that waited for their open trades to close move to their partner's spread

    def bonuses(self):
        r = check_bonus_conditions()
        return f"checked {r['checked']}, released {r['released']}, removed {r['removed']}" + (f", error: {r['error']}" if r["error"] else "")

    def copy_fees(self):
        res = settle_fees(due_only=True)
        problems = [s for s in res if s.error]
        return f"{len(res)} due, collected {sum(s.fee for s in res if s.ok)}" + (f", {len(problems)} problem(s)" if problems else "")

    def telegram_alerts(self):
        return telegram.tick() or "not set up"

    def email_statements(self):
        return statements.send_due()

    def team_report(self):
        return team_report.send_due()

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
