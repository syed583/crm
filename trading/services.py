"""Rules for competitions, strategies/subscriptions, fee settlement and PAMM. Trade mirroring itself is in copier.py."""

from __future__ import annotations

import time
from decimal import Decimal

from django.db import transaction as db_tx
from django.db.models import Q
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction, log
from clients.services import AccountRuleError, staff_post_transaction
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import Contest, ContestEntry, FeeSettlement, PammFund, PammInvestment, Strategy, Subscription


# ------------------------------------------------------------------ competitions

def join_contest(contest: Contest, client: Client, account: TradingAccount, *, nickname: str = "", request=None) -> ContestEntry:
    if not contest.is_joinable:
        raise AccountRuleError("This competition is not open for joining.")
    if contest.is_full:
        raise AccountRuleError("This competition is full.")
    if contest.kyc_required and not client.kyc_approved:
        raise AccountRuleError("This competition needs approved KYC.")
    if contest.one_entry_per_client and ContestEntry.objects.filter(contest=contest, client=client).exists():
        raise AccountRuleError("You already take part in this competition with another account.")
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
    fee_tx = None
    start_equity = state.equity
    if contest.entry_fee > 0:
        if Decimal(str(state.equity)) - contest.entry_fee < contest.min_equity:
            raise AccountRuleError(f"Equity must cover the {contest.entry_fee} USD entry fee and still be at least {contest.min_equity}.")
        fee_tx = staff_post_transaction(account, Transaction.Type.WITHDRAWAL, contest.entry_fee, method="internal", reference=f"contest {contest.pk} entry",
                                        note=f"Entry fee {contest.name}", actor=client.user, request=request)
        start_equity = state.equity - float(contest.entry_fee)
    entry = ContestEntry.objects.create(contest=contest, client=client, account=account, nickname=nickname[:40], entry_fee_tx=fee_tx,
                                        start_equity=start_equity, last_equity=start_equity, last_updated=timezone.now())
    log("contest_joined", actor=client.user, client=client, account=account, request=request, detail=f"{contest.name} with {account.login}")
    return entry


def refresh_contest(contest: Contest) -> int:
    """Recompute every entry: return and profit net of deposits since joining, closed trades, drawdown disqualification, then ranks.

    Prizes are paid only after a successful read from MT5, so a finished competition is never settled on stale figures.
    """
    n = 0
    read_ok = True
    try:
        with get_manager_service() as svc:
            for e in contest.entries.select_related("account"):
                if e.account.backend != svc.backend:
                    continue
                state = svc.account_state(e.account.login)
                net_dep = sum((float(t.signed_amount) for t in e.account.transactions.filter(status="completed", requested_at__gte=e.joined_at,
                                                                                          type__in=["deposit", "withdrawal", "wallet_in", "bonus", "ib_commission"]).exclude(pk=e.entry_fee_tx_id or 0)), 0.0)
                e.last_equity = state.equity
                e.last_profit = round(state.equity - e.start_equity - net_dep, 2)
                e.last_return_pct = round(100.0 * e.last_profit / e.start_equity, 2) if e.start_equity else 0.0
                e.trades = sum(1 for d in svc.deals(e.account.login, int(e.joined_at.timestamp()), int(time.time()) + 86400)
                               if d.action in (0, 1) and d.entry in (1, 2, 3))
                if contest.max_drawdown_pct > 0 and not e.disqualified and e.start_equity and state.equity <= e.start_equity * (1 - float(contest.max_drawdown_pct) / 100):
                    e.disqualified, e.disqualify_reason = True, f"drawdown over {contest.max_drawdown_pct}%"
                e.last_updated = timezone.now()
                e.save(update_fields=["last_equity", "last_profit", "last_return_pct", "trades", "disqualified", "disqualify_reason", "last_updated"])
                n += 1
    except ManagerServiceError:
        read_ok = False
    rank = 0
    for e in contest.leaderboard():
        new_rank = None
        if e.qualified:
            rank += 1
            new_rank = rank
        if e.rank != new_rank:
            e.rank = new_rank
            e.save(update_fields=["rank"])
    now = timezone.now()
    if contest.status == Contest.Status.OPEN and now >= contest.starts_at:
        contest.status = Contest.Status.RUNNING
        contest.save(update_fields=["status"])
    if contest.status in (Contest.Status.OPEN, Contest.Status.RUNNING) and now >= contest.ends_at:
        contest.status = Contest.Status.FINISHED
        contest.save(update_fields=["status"])
    if contest.status == Contest.Status.FINISHED and contest.auto_pay_prizes and read_ok and not contest.prizes_paid_at and contest.prize_list:
        pay_prizes(contest)   # retried on later refreshes until every due prize is paid
    return n


def pay_prizes(contest: Contest, *, actor=None, request=None) -> list[ContestEntry]:
    """Pay the configured prize per place to the qualified winners' accounts. Each entry is paid once; a failed payment is retried on
    the next call, and prizes_paid_at is set only when every due prize has gone out."""
    if contest.prizes_paid_at or not contest.prize_list:
        return []
    paid, failed = [], 0
    tx_type = Transaction.Type.BONUS if contest.prize_form == "bonus" else Transaction.Type.CREDIT_IN
    for e in contest.leaderboard():
        if not e.rank or e.rank > len(contest.prize_list) or e.prize_tx_id or e.prize_amount is not None:
            continue
        amount = contest.prize_list[e.rank - 1]
        if amount <= 0:
            continue
        from clients import wallet
        # a cash prize goes to the wallet if the client prefers that, and always for practice accounts
        if contest.prize_form == "bonus" and (wallet.wants_wallet(e.client) or e.account.kind == "demo"):
            wallet.credit(e.client, amount, "prize", reference=f"prize:{e.pk}", note=f"{contest.name}: place {e.rank}", actor=actor, request=request)
            e.prize_amount = amount
            e.save(update_fields=["prize_amount"])
            paid.append(e)
            log("contest_prize_paid", actor=actor, client=e.client, account=e.account, request=request, detail=f"{contest.name}: place {e.rank}, {amount} to wallet")
            continue
        try:
            e.prize_tx = staff_post_transaction(e.account, tx_type, amount, method="internal", reference=f"contest {contest.pk} prize",
                                                note=f"{contest.name}: place {e.rank}", actor=actor, request=request)
            e.prize_amount = amount
            e.save(update_fields=["prize_tx", "prize_amount"])
            paid.append(e)
            log("contest_prize_paid", actor=actor, client=e.client, account=e.account, request=request, detail=f"{contest.name}: place {e.rank}, {amount}")
        except (ManagerServiceError, AccountRuleError) as exc:
            failed += 1
            log("contest_prize_failed", actor=actor, client=e.client, account=e.account, request=request, detail=f"{contest.name}: {exc}")
    if not failed:
        contest.prizes_paid_at = timezone.now()
        contest.save(update_fields=["prizes_paid_at"])
    return paid


# ------------------------------------------------------------------ social trading

def create_strategy(client: Client, account: TradingAccount, *, name: str, description: str, fee_pct: Decimal, request=None, **terms) -> Strategy:
    if account.client_id != client.pk or account.kind != TradingAccount.Kind.LIVE:
        raise AccountRuleError("Choose one of your live accounts.")
    if hasattr(account, "strategy"):
        raise AccountRuleError("This account is already a strategy.")
    if Subscription.objects.filter(account=account, status="active").exists():
        raise AccountRuleError("An account that copies others cannot be a strategy.")
    s = Strategy.objects.create(client=client, account=account, name=name[:60], description=description[:2000], performance_fee_pct=fee_pct, **terms)
    log("strategy_created", actor=client.user, client=client, account=account, request=request, detail=name)
    return s


def follow(strategy: Strategy, client: Client, account: TradingAccount, *, mode: str, ratio: Decimal, max_lot: Decimal, max_drawdown_pct: Decimal = Decimal("0"), request=None) -> Subscription:
    if strategy.status != Strategy.Status.ACTIVE:
        raise AccountRuleError("This strategy is not active.")
    if strategy.max_followers and strategy.subscriptions.filter(status="active").exclude(account=account).count() >= strategy.max_followers:
        raise AccountRuleError("This strategy has reached its maximum number of followers.")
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
        last = max([d.ticket for d in svc.deals(strategy.account.login, int(time.time()) - 30 * 86400, int(time.time()) + 86400)] or [0])
        # the follower's own deals closed before following are not part of any fee period
        settled = max([d.ticket for d in svc.deals(account.login, int(time.time()) - 86400, int(time.time()) + 86400)] or [0])
    if Decimal(str(state.equity)) < strategy.min_follow_equity:
        raise AccountRuleError(f"Equity must be at least {strategy.min_follow_equity} to follow.")
    sub, _ = Subscription.objects.update_or_create(strategy=strategy, account=account, defaults={
        "client": client, "mode": mode, "ratio": ratio, "max_lot": max_lot, "status": Subscription.Status.ACTIVE,
        "stopped_at": None, "last_master_deal": last, "max_drawdown_pct": max_drawdown_pct, "start_equity": state.equity, "peak_equity": state.equity,
        "stop_reason": "", "carried_loss": Decimal("0"), "settled_deal": settled})
    strategy.stat_followers = strategy.subscriptions.filter(status="active").count()
    strategy.save(update_fields=["stat_followers"])
    log("strategy_followed", actor=client.user, client=client, account=account, request=request, detail=f"{strategy.name} {mode} x{ratio}")
    return sub


def unfollow(sub: Subscription, *, actor, request=None, reason: str = "") -> Subscription:
    sub.status, sub.stopped_at, sub.stop_reason = Subscription.Status.STOPPED, timezone.now(), reason[:60]
    sub.save(update_fields=["status", "stopped_at", "stop_reason"])
    sub.strategy.stat_followers = sub.strategy.subscriptions.filter(status="active").count()
    sub.strategy.save(update_fields=["stat_followers"])
    log("strategy_unfollowed", actor=actor, client=sub.client, account=sub.account, request=request, detail=sub.strategy.name + (f" ({reason})" if reason else ""))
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


def settle_fees(days: int = 30, *, actor=None, due_only: bool = False) -> list[FeeSettlement]:
    """Charge followers their copy-trading fees and pay the strategy owner.

    The performance fee counts only trades the copier opened for the follower, never the follower's own.
    A follower who has stopped is still settled, so stopping does not avoid the fee on trades already copied.
    With due_only, a subscription is settled only once every copy_settle_days (Settings).
    """
    import os
    from core.models import Setting
    from core.parsing import safe_int
    out = []
    now = timezone.now()
    now_ts = int(time.time())
    interval = timezone.timedelta(days=safe_int(Setting.get("copy_settle_days"), 7, 1))
    recent_stop = Q(status="stopped", stopped_at__gte=now - timezone.timedelta(days=90))
    for sub in Subscription.objects.filter(Q(status="active") | recent_stop).select_related("strategy__account", "account", "strategy__client"):
        last = sub.settlements.filter(ok=True).order_by("-period_end").first()
        start = last.period_end if last else sub.started_at
        if due_only and now - start < interval:
            continue
        copied = set(sub.events.filter(action="open", executed=True, follower_ticket__isnull=False).values_list("follower_ticket", flat=True))
        try:
            with get_manager_service() as svc:
                backend = svc.backend
                deals = [d for d in svc.deals(sub.account.login, int(start.timestamp()) - 60, now_ts + 86400)
                         if d.action in (0, 1) and d.position_id in copied and d.ticket > sub.settled_deal] if copied else []
        except ManagerServiceError as exc:
            out.append(FeeSettlement.objects.create(subscription=sub, period_start=start, period_end=now, net_profit=0, fee=0, ok=False, error=str(exc)[:255]))
            continue
        max_ticket = max([d.ticket for d in deals] or [sub.settled_deal])
        strat = sub.strategy
        net = Decimal(str(round(sum(d.profit + d.swap + d.commission for d in deals), 2)))
        # performance fee, with the high-water mark carrying earlier losses forward
        chargeable = net - sub.carried_loss if strat.high_water_mark else net
        perf = (chargeable * strat.performance_fee_pct / Decimal("100")).quantize(Decimal("0.01")) if chargeable > 0 else Decimal("0")
        new_carry = Decimal("0") if chargeable > 0 else -chargeable
        # fixed fee pro-rata per 30 days up to the day copying stopped; nothing while real copying is switched off
        until = sub.stopped_at if sub.status == "stopped" and sub.stopped_at else now
        paid_days = Decimal(max((until - start).total_seconds(), 0)) / Decimal(86400)
        from .copier import switched_on
        copying = backend != "live" or switched_on()
        sub_fee = (strat.subscription_fee * paid_days / Decimal(30)).quantize(Decimal("0.01")) if strat.subscription_fee > 0 and copying else Decimal("0")
        lots = sum((Decimal(str(e.follower_lots)) for e in sub.events.filter(action="open", executed=True, created_at__gte=start, created_at__lt=now)), Decimal("0"))
        lot_fee = (lots * strat.fee_per_lot).quantize(Decimal("0.01")) if strat.fee_per_lot > 0 else Decimal("0")
        fee = perf + sub_fee + lot_fee
        if sub.status == "stopped" and fee <= 0 and not deals:
            continue
        broker_fee = (fee * strat.broker_share_pct / Decimal("100")).quantize(Decimal("0.01")) if strat.broker_share_pct > 0 else Decimal("0")
        st = FeeSettlement(subscription=sub, period_start=start, period_end=now, net_profit=net, fee=fee, performance_fee=perf,
                           subscription_fee=sub_fee, lot_fee=lot_fee, broker_fee=broker_fee)
        if fee > 0:
            try:
                st.charge_tx = staff_post_transaction(sub.account, Transaction.Type.WITHDRAWAL, fee, method="internal",
                                                      reference=f"copy fee {strat.pk}", note=f"Copy trading fee for {strat.name}", actor=actor)
            except (ManagerServiceError, AccountRuleError) as exc:
                st.ok, st.error = False, str(exc)[:255]       # nothing was taken: it is tried again next time
                st.save()
                out.append(st)
                continue
        # the follower has paid (or owes nothing): move the markers now so this is never charged again
        if strat.high_water_mark:
            sub.carried_loss = new_carry
        sub.settled_deal = max_ticket
        sub.save(update_fields=["carried_loss", "settled_deal"])
        st.ok = True
        if fee - broker_fee > 0:
            try:
                st.payout_tx = staff_post_transaction(strat.account, Transaction.Type.DEPOSIT, fee - broker_fee, method="internal",
                                                      reference=f"copy fee from {sub.account.login}", note="Copy trading fee income", actor=actor)
            except (ManagerServiceError, AccountRuleError) as exc:
                st.error = f"Collected, but the strategy owner was not paid {fee - broker_fee}: {exc}"[:255]
                log("copy_fee_owner_unpaid", actor=actor, client=strat.client, account=strat.account, detail=st.error)
        st.save()
        out.append(st)
    return out


# ------------------------------------------------------------------ PAMM

def update_nav(fund: PammFund) -> float:
    with get_manager_service() as svc:
        state = svc.account_state(fund.master_account.login)
    fund.refresh_from_db(fields=["total_units"])
    fund.last_equity = state.equity
    if fund.total_units <= 0 and state.equity > 0:
        # the manager's own money is the first capital in the fund: it gets units at a value of 1.0 per unit
        fund.total_units = Decimal(str(round(state.equity, 2)))
        fund.save(update_fields=["total_units"])
    fund.last_nav = (state.equity / float(fund.total_units)) if fund.total_units > 0 else 1.0
    fund.nav_updated = timezone.now()
    fund.save(update_fields=["last_equity", "last_nav", "nav_updated"])
    return fund.last_nav


def invest(fund: PammFund, client: Client, source: TradingAccount, amount: Decimal, *, actor=None, request=None) -> PammInvestment:
    actor = actor or client.user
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
                                                   reference=f"PAMM {fund.pk} in", note=f"Investment into {fund.name}", actor=actor, request=request)
        inv.invest_in_tx = staff_post_transaction(fund.master_account, Transaction.Type.DEPOSIT, amount, method="internal",
                                                  reference=f"PAMM {fund.pk} from {source.login}", note=f"Investor {client.pk}", actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        problem = str(exc)
        if inv.invest_out_tx is not None:      # it left the investor but never reached the fund: give it back
            try:
                staff_post_transaction(source, Transaction.Type.DEPOSIT, amount, method="internal", reference=f"PAMM {fund.pk} refund",
                                       note=f"Investment into {fund.name} failed", actor=actor, request=request)
                problem += " (your money was returned)"
            except (ManagerServiceError, AccountRuleError) as again:
                problem += f" (NOT returned to {source.login}, post it by hand: {again})"
                log("pamm_refund_failed", actor=actor, client=client, account=source, detail=f"{amount} {again}"[:250])
        inv.status, inv.error = PammInvestment.Status.FAILED, problem[:255]
        inv.save()
        raise AccountRuleError(f"Investment failed: {problem}")
    inv.units = (amount / Decimal(str(nav))).quantize(Decimal("0.000001"))
    inv.save()
    fund.refresh_from_db(fields=["total_units"])
    fund.total_units = (fund.total_units or Decimal("0")) + inv.units
    fund.save(update_fields=["total_units"])
    log("pamm_invested", actor=actor, client=client, account=source, request=request, detail=f"{amount} into {fund.name} at NAV {nav:.4f}")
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
    except (ManagerServiceError, AccountRuleError) as exc:
        inv.error = str(exc)[:255]
        inv.save(update_fields=["error"])
        raise AccountRuleError(f"Redemption failed: {exc}")
    # the money has left the fund: close the units now, so a retry can never take it a second time
    inv.status, inv.redeemed_amount, inv.redeemed_fee, inv.redeemed_at = PammInvestment.Status.REDEEMED, payout, fee, timezone.now()
    inv.save()
    fund.refresh_from_db(fields=["total_units"])
    fund.total_units = max(fund.total_units - inv.units, Decimal("0"))
    fund.save(update_fields=["total_units"])
    try:
        staff_post_transaction(inv.source_account, Transaction.Type.DEPOSIT, payout, method="internal",
                               reference=f"PAMM {fund.pk} redemption", note=f"Redemption from {fund.name}", actor=actor, request=request)
        if fee > 0:
            manager_acc = fund.manager.accounts.filter(kind="live", status="active").exclude(pk=fund.master_account_id).first() or fund.master_account
            staff_post_transaction(manager_acc, Transaction.Type.DEPOSIT, fee, method="internal",
                                   reference=f"PAMM {fund.pk} fee", note="Performance fee", actor=actor, request=request)
    except (ManagerServiceError, AccountRuleError) as exc:
        inv.error = f"Taken from the fund but not fully paid out, post it by hand: {exc}"[:255]
        inv.save(update_fields=["error"])
        log("pamm_payout_failed", actor=actor, client=inv.client, account=inv.source_account, request=request, detail=inv.error)
        raise AccountRuleError(inv.error)
    log("pamm_redeemed", actor=actor, client=inv.client, account=inv.source_account, request=request, detail=f"{payout} (fee {fee}) from {fund.name}")
    return inv
