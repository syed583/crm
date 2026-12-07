"""Rules for competitions, strategies/subscriptions, fee settlement and PAMM. Trade mirroring itself is in copier.py."""

from __future__ import annotations

import time
from decimal import Decimal

from django.db import transaction as db_tx
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction, log
from clients.services import AccountRuleError, staff_post_transaction
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import Contest, ContestEntry, FeeSettlement, PammFund, PammInvestment, Strategy, Subscription


# ------------------------------------------------------------------ competitions

def join_contest(contest: Contest, client: Client, account: TradingAccount, *, nickname: str = "", request=None) -> ContestEntry:
    if not contest.is_joinable:
        raise AccountRuleError("This competition is not open for joining.")
    if account.client_id != client.pk:
        raise AccountRuleError("That account is not yours.")
    if contest.account_kind != "any" and account.kind != contest.account_kind:
        raise AccountRuleError(f"This competition is for {contest.get_account_kind_display().lower()}.")
    if ContestEntry.objects.filter(contest=contest, account=account).exists():
        raise AccountRuleError("This account already takes part.")
    with get_manager_service() as svc:
        state = svc.account_state(account.login)
    if Decimal(str(state.equity)) < contest.min_equity or state.equity <= 0:
        raise AccountRuleError(f"Equity must be at least {contest.min_equity} to join.")
    entry = ContestEntry.objects.create(contest=contest, client=client, account=account, nickname=nickname[:40],
                                        start_equity=state.equity, last_equity=state.equity, last_updated=timezone.now())
    log("contest_joined", actor=client.user, client=client, account=account, request=request, detail=f"{contest.name} with {account.login}")
    return entry


def refresh_contest(contest: Contest) -> int:
    """Recompute every entry's return: (equity - start - net deposits since joining) / start."""
    n = 0
    try:
        with get_manager_service() as svc:
            for e in contest.entries.select_related("account"):
                if e.account.backend != svc.backend:
                    continue
                state = svc.account_state(e.account.login)
                net_dep = sum((t.signed_amount for t in e.account.transactions.filter(status="completed", requested_at__gte=e.joined_at,
                                                                                   type__in=["deposit", "withdrawal"])), 0.0)
                e.last_equity = state.equity
                e.last_return_pct = round(100.0 * (state.equity - e.start_equity - net_dep) / e.start_equity, 2) if e.start_equity else 0.0
                e.last_updated = timezone.now()
                e.save(update_fields=["last_equity", "last_return_pct", "last_updated"])
                n += 1
    except ManagerServiceError:
        pass
    now = timezone.now()
    if contest.status == Contest.Status.OPEN and now >= contest.starts_at:
        contest.status = Contest.Status.RUNNING
        contest.save(update_fields=["status"])
    if contest.status in (Contest.Status.OPEN, Contest.Status.RUNNING) and now >= contest.ends_at:
        contest.status = Contest.Status.FINISHED
        contest.save(update_fields=["status"])
    return n


# ------------------------------------------------------------------ social trading

def create_strategy(client: Client, account: TradingAccount, *, name: str, description: str, fee_pct: Decimal, request=None) -> Strategy:
    if account.client_id != client.pk or account.kind != TradingAccount.Kind.LIVE:
        raise AccountRuleError("Choose one of your live accounts.")
    if hasattr(account, "strategy"):
        raise AccountRuleError("This account is already a strategy.")
    if Subscription.objects.filter(account=account, status="active").exists():
        raise AccountRuleError("An account that copies others cannot be a strategy.")
    s = Strategy.objects.create(client=client, account=account, name=name[:60], description=description[:2000], performance_fee_pct=fee_pct)
    log("strategy_created", actor=client.user, client=client, account=account, request=request, detail=name)
    return s


def follow(strategy: Strategy, client: Client, account: TradingAccount, *, mode: str, ratio: Decimal, max_lot: Decimal, request=None) -> Subscription:
    if strategy.status != Strategy.Status.ACTIVE:
        raise AccountRuleError("This strategy is not active.")
    if account.client_id != client.pk or account.kind != TradingAccount.Kind.LIVE:
        raise AccountRuleError("Choose one of your live accounts.")
    if account.pk == strategy.account_id:
        raise AccountRuleError("An account cannot copy itself.")
    if hasattr(account, "strategy"):
        raise AccountRuleError("A strategy account cannot copy another strategy.")
    if Subscription.objects.filter(account=account, status="active").exists():
        raise AccountRuleError("This account already copies a strategy. Stop that first.")
    with get_manager_service() as svc:
        state = svc.account_state(account.login)
        last = max([d.ticket for d in svc.deals(strategy.account.login, int(time.time()) - 86400, int(time.time()) + 86400)] or [0])
    if Decimal(str(state.equity)) < strategy.min_follow_equity:
        raise AccountRuleError(f"Equity must be at least {strategy.min_follow_equity} to follow.")
    sub, _ = Subscription.objects.update_or_create(strategy=strategy, account=account, defaults={
        "client": client, "mode": mode, "ratio": ratio, "max_lot": max_lot, "status": Subscription.Status.ACTIVE,
        "stopped_at": None, "last_master_deal": last})
    strategy.stat_followers = strategy.subscriptions.filter(status="active").count()
    strategy.save(update_fields=["stat_followers"])
    log("strategy_followed", actor=client.user, client=client, account=account, request=request, detail=f"{strategy.name} {mode} x{ratio}")
    return sub


def unfollow(sub: Subscription, *, actor, request=None) -> Subscription:
    sub.status, sub.stopped_at = Subscription.Status.STOPPED, timezone.now()
    sub.save(update_fields=["status", "stopped_at"])
    sub.strategy.stat_followers = sub.strategy.subscriptions.filter(status="active").count()
    sub.strategy.save(update_fields=["stat_followers"])
    log("strategy_unfollowed", actor=actor, client=sub.client, account=sub.account, request=request, detail=sub.strategy.name)
    return sub


def refresh_strategy_stats(days: int = 30) -> int:
    n = 0
    now = int(time.time())
    try:
        with get_manager_service() as svc:
            for s in Strategy.objects.select_related("account"):
                if s.account.backend != svc.backend:
                    continue
                deals = [d for d in svc.deals(s.account.login, now - days * 86400, now + 86400) if d.action in (0, 1) and d.entry in (1, 2, 3)]
                state = svc.account_state(s.account.login)
                profit = sum(d.profit + d.swap + d.commission for d in deals)
                base = max(state.equity - profit, 1.0)
                s.stat_return_30d = round(100.0 * profit / base, 2)
                s.stat_trades_30d = len(deals)
                s.stat_win_rate = round(100.0 * sum(1 for d in deals if d.profit > 0) / len(deals), 1) if deals else 0.0
                s.stat_followers = s.subscriptions.filter(status="active").count()
                s.stats_updated = timezone.now()
                s.save()
                n += 1
    except ManagerServiceError:
        pass
    return n


def settle_fees(days: int = 30, *, actor=None) -> list[FeeSettlement]:
    """Charge each active follower the performance fee on net closed profit since the last settlement; pay it to the strategy owner."""
    out = []
    now = timezone.now()
    now_ts = int(time.time())
    for sub in Subscription.objects.filter(status="active").select_related("strategy__account", "account", "strategy__client"):
        last = sub.settlements.filter(ok=True).order_by("-period_end").first()
        start = last.period_end if last else sub.started_at
        try:
            with get_manager_service() as svc:
                deals = [d for d in svc.deals(sub.account.login, int(start.timestamp()), now_ts + 86400)
                         if d.action in (0, 1) and d.entry in (1, 2, 3) and d.time >= int(start.timestamp())]
        except ManagerServiceError as exc:
            out.append(FeeSettlement.objects.create(subscription=sub, period_start=start, period_end=now, net_profit=0, fee=0, ok=False, error=str(exc)[:255]))
            continue
        net = Decimal(str(round(sum(d.profit + d.swap + d.commission for d in deals), 2)))
        fee = (net * sub.strategy.performance_fee_pct / Decimal("100")).quantize(Decimal("0.01")) if net > 0 else Decimal("0")
        st = FeeSettlement(subscription=sub, period_start=start, period_end=now, net_profit=net, fee=fee)
        if fee <= 0:
            st.ok = True
            st.save()
            out.append(st)
            continue
        try:
            st.charge_tx = staff_post_transaction(sub.account, Transaction.Type.WITHDRAWAL, fee, method="internal",
                                                  reference=f"perf fee {sub.strategy.pk}", note=f"Performance fee for {sub.strategy.name}", actor=actor)
            st.payout_tx = staff_post_transaction(sub.strategy.account, Transaction.Type.DEPOSIT, fee, method="internal",
                                                  reference=f"perf fee from {sub.account.login}", note="Performance fee income", actor=actor)
            st.ok = True
        except (ManagerServiceError, AccountRuleError) as exc:
            st.ok, st.error = False, str(exc)[:255]
        st.save()
        out.append(st)
    return out


# ------------------------------------------------------------------ PAMM

def update_nav(fund: PammFund) -> float:
    with get_manager_service() as svc:
        state = svc.account_state(fund.master_account.login)
    fund.last_equity = state.equity
    if fund.total_units <= 0 and state.equity > 0:
        # the manager's own money is the first capital in the fund: it gets units at a value of 1.0 per unit
        fund.total_units = Decimal(str(round(state.equity, 2)))
        fund.save(update_fields=["total_units"])
    fund.last_nav = (state.equity / float(fund.total_units)) if fund.total_units > 0 else 1.0
    fund.nav_updated = timezone.now()
    fund.save(update_fields=["last_equity", "last_nav", "nav_updated"])
    return fund.last_nav


def invest(fund: PammFund, client: Client, source: TradingAccount, amount: Decimal, *, request=None) -> PammInvestment:
    if fund.status != PammFund.Status.OPEN:
        raise AccountRuleError("This fund is not open to investors.")
    if source.client_id != client.pk or source.kind != TradingAccount.Kind.LIVE:
        raise AccountRuleError("Choose one of your live accounts.")
    if amount < fund.min_investment:
        raise AccountRuleError(f"Minimum investment is {fund.min_investment}.")
    nav = update_nav(fund)
    if fund.max_fund_equity > 0 and Decimal(str(fund.last_equity)) + amount > fund.max_fund_equity:
        raise AccountRuleError(f"The fund accepts at most {fund.max_fund_equity} in total and is nearly full.")
    inv = PammInvestment(fund=fund, client=client, source_account=source, amount=amount, nav_in=nav)
    try:
        inv.invest_out_tx = staff_post_transaction(source, Transaction.Type.WITHDRAWAL, amount, method="internal",
                                                   reference=f"PAMM {fund.pk} in", note=f"Investment into {fund.name}", actor=client.user, request=request)
        inv.invest_in_tx = staff_post_transaction(fund.master_account, Transaction.Type.DEPOSIT, amount, method="internal",
                                                  reference=f"PAMM {fund.pk} from {source.login}", note=f"Investor {client.pk}", actor=client.user, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        inv.status, inv.error = PammInvestment.Status.FAILED, str(exc)[:255]
        inv.save()
        raise AccountRuleError(f"Investment failed: {exc}")
    inv.units = (amount / Decimal(str(nav))).quantize(Decimal("0.000001"))
    inv.save()
    fund.total_units = (fund.total_units or Decimal("0")) + inv.units
    fund.save(update_fields=["total_units"])
    log("pamm_invested", actor=client.user, client=client, account=source, request=request, detail=f"{amount} into {fund.name} at NAV {nav:.4f}")
    return inv


def redeem(inv: PammInvestment, *, actor, request=None) -> PammInvestment:
    if inv.status != PammInvestment.Status.ACTIVE:
        raise AccountRuleError("Already redeemed.")
    fund = inv.fund
    now = timezone.now()
    if fund.lockin_days and not getattr(actor, "is_staff", False) and inv.created_at + timezone.timedelta(days=fund.lockin_days) > now:
        until = inv.created_at + timezone.timedelta(days=fund.lockin_days)
        raise AccountRuleError(f"This investment is locked until {until:%d %b %Y}.")
    nav = update_nav(fund)
    gross = (inv.units * Decimal(str(nav))).quantize(Decimal("0.01"))
    profit = gross - inv.amount
    fee = (profit * fund.performance_fee_pct / Decimal("100")).quantize(Decimal("0.01")) if profit > 0 else Decimal("0")
    if fund.management_fee_pct > 0:
        days = max((now - inv.created_at).days, 0)
        fee += (gross * fund.management_fee_pct / Decimal("100") * Decimal(days) / Decimal(365)).quantize(Decimal("0.01"))
    fee = min(fee, gross)
    payout = gross - fee
    try:
        staff_post_transaction(fund.master_account, Transaction.Type.WITHDRAWAL, gross, method="internal",
                               reference=f"PAMM {fund.pk} out", note=f"Redemption investor {inv.client_id}", actor=actor, request=request)
        staff_post_transaction(inv.source_account, Transaction.Type.DEPOSIT, payout, method="internal",
                               reference=f"PAMM {fund.pk} redemption", note=f"Redemption from {fund.name}", actor=actor, request=request)
        if fee > 0:
            manager_acc = fund.manager.accounts.filter(kind="live", status="active").exclude(pk=fund.master_account_id).first() or fund.master_account
            staff_post_transaction(manager_acc, Transaction.Type.DEPOSIT, fee, method="internal",
                                   reference=f"PAMM {fund.pk} fee", note="Performance fee", actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        inv.error = str(exc)[:255]
        inv.save(update_fields=["error"])
        raise AccountRuleError(f"Redemption failed: {exc}")
    inv.status, inv.redeemed_amount, inv.redeemed_fee, inv.redeemed_at = PammInvestment.Status.REDEEMED, payout, fee, timezone.now()
    inv.save()
    fund.total_units = max(fund.total_units - inv.units, Decimal("0"))
    fund.save(update_fields=["total_units"])
    log("pamm_redeemed", actor=actor, client=inv.client, account=inv.source_account, request=request, detail=f"{payout} (fee {fee}) from {fund.name}")
    return inv
