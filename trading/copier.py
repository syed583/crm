"""Copy-trading engine: mirrors a strategy account's new and closed deals onto its followers.

The CRM server runs it every few seconds once the owner switches copying on (admin, Copy trading page);
``python manage.py run_copier`` does the same as a separate service. While it is off nothing new is copied, but
trades already copied are still closed when the master closes them, so nobody is left holding one.
"""

from __future__ import annotations

import os
import time

from django.conf import settings
from django.db.models import Exists, OuterRef
from django.utils import timezone

from core.models import Setting
from core.parsing import safe_int
from core.scheduler import take_lock
from mt5.manager_service import ManagerServiceError, get_manager_service

from . import alerts
from .models import CopyEvent, Strategy, Subscription


def switched_on() -> bool:
    return os.environ.get("CRM_COPIER_EXECUTE", "0") == "1" or Setting.get("copier_on") == "1"


def running() -> bool:
    """Has the engine made a pass lately? On the live server it is its own service, which may be missing or stopped."""
    return time.time() - safe_int(Setting.get("copier_seen"), 0, 0) < 120


def _beat() -> None:
    now = int(time.time())
    if now - safe_int(Setting.get("copier_seen"), 0, 0) >= 30:
        Setting.set("copier_seen", str(now))


def open_copies() -> bool:
    """Is any follower still holding a trade this engine opened?"""
    closed = CopyEvent.objects.filter(action="close", executed=True, subscription=OuterRef("subscription"), master_position=OuterRef("master_position"))
    return CopyEvent.objects.filter(action="open", executed=True, subscription__status=Subscription.Status.ACTIVE).exclude(Exists(closed)).exists()


def tick() -> dict | None:
    """One automatic pass, only when there is something it may do."""
    return run_once() if switched_on() or open_copies() else None


def _drawdown_check(sub: Subscription, equity: float, execute: bool = True) -> bool:
    """Track the follower's peak equity; stop copying when it falls max_drawdown_pct below the peak. Returns True when the limit is hit.

    In a dry run the breach is only reported (the subscription is left active), so a preview pass changes nothing."""
    changed = []
    if sub.start_equity is None:
        sub.start_equity = equity
        changed.append("start_equity")
    if sub.peak_equity is None or equity > sub.peak_equity:
        sub.peak_equity = equity
        changed.append("peak_equity")
    if changed:
        sub.save(update_fields=changed)
    if sub.max_drawdown_pct > 0 and sub.peak_equity and equity <= sub.peak_equity * (1 - float(sub.max_drawdown_pct) / 100):
        if execute:
            from .services import unfollow
            unfollow(sub, actor=None, reason=f"drawdown {sub.max_drawdown_pct}% reached")
        return True
    return False


def _follower_lots(sub: Subscription, master_lots: float, master_equity: float, follower_equity: float) -> float:
    if sub.mode == Subscription.Mode.FIXED:
        lots = float(sub.fixed_lot)
    elif sub.mode == Subscription.Mode.RATIO:
        lots = master_lots * float(sub.ratio)
    else:
        lots = master_lots * (follower_equity / master_equity) * float(sub.risk_pct) / 100 if master_equity > 0 else 0.0
    lots = min(lots, float(sub.max_lot))
    size = max(round(lots, 2), 0.0)
    if size <= 0 and lots > 0 and sub.min_lot_floor:     # a small account next to a big one: the broker's smallest trade instead of none
        size = min(0.01, float(sub.max_lot))
    return size


LOOK_BACK = 30 * 86400   # how far back master deals are read, so a close is not missed while the copier was off
MAX_OPEN_AGE = 300       # an open older than this is not copied: the price has moved on


def _close(svc, sub: Subscription, ev: CopyEvent, opener: CopyEvent, out: dict) -> None:
    first = not ev.result           # a close that keeps failing is reported once
    try:
        ok = svc.close_position(sub.account.login, opener.follower_ticket, comment=f"copy close:{ev.master_deal}")
        ev.executed, ev.result = ok, "closed" if ok else "follower position not found"
        out["closed" if ok else "skipped"] += 1
        if ok:
            alerts.trade(sub.client, f"Closed the trade copied from {sub.strategy.name}: {ev.symbol}.", sub.account)
    except ManagerServiceError as exc:
        ev.result = str(exc)[:255]       # tried again on the next pass
        out["errors"] += 1
        if first:
            alerts.notice(sub.client, f"A trade copied from {sub.strategy.name} ({ev.symbol}) could not be closed yet. We keep trying; you can also close it yourself in MT5.", sub.account)
            alerts.failed(sub, f"Close of {ev.symbol} failed: {ev.result}")
    ev.save()


def _opener(sub: Subscription, master_position: int) -> CopyEvent | None:
    return sub.events.filter(action="open", executed=True, follower_ticket__isnull=False, master_position=master_position).first()


def run_once(execute: bool | None = None) -> dict:
    """Process new master deals for every active subscription. Returns counters.

    execute None follows the owner's switch: off means no new copies, but open copies are still closed."""
    _beat()
    opens = switched_on() if execute is None else execute
    closes = opens or (execute is None and open_copies())
    out = {"strategies": 0, "subscriptions": 0, "opened": 0, "closed": 0, "skipped": 0, "errors": 0, "dry_run": not opens}
    followed = [Strategy.Status.ACTIVE, Strategy.Status.PAUSED]     # a paused trader's closes are still followed
    if not Subscription.objects.filter(status=Subscription.Status.ACTIVE, strategy__status__in=followed).exists():
        return out
    lock = take_lock(settings.COPIER_LOCK)      # two passes at once could both act on the same trade
    if lock is None:
        out["error"] = "another copier pass is running"
        return out
    try:
        _copy(out, opens, closes, followed)
    finally:
        lock.close()
    return out


def _copy(out: dict, opens: bool, closes: bool, followed: list) -> None:
    now = int(time.time())
    try:
        with get_manager_service() as svc:
            for strategy in Strategy.objects.filter(status__in=followed).select_related("account"):
                if strategy.account.backend != svc.backend:
                    continue
                subs = list(strategy.subscriptions.filter(status=Subscription.Status.ACTIVE, account__backend=svc.backend).select_related("account"))
                if not subs:
                    continue
                out["strategies"] += 1
                deals = sorted(svc.deals(strategy.account.login, now - LOOK_BACK, now + 86400), key=lambda d: d.ticket)
                server_now = svc.server_time()
                master_state = svc.account_state(strategy.account.login)
                for sub in subs:
                    out["subscriptions"] += 1
                    f_state = svc.account_state(sub.account.login)
                    may_open = opens and strategy.status == Strategy.Status.ACTIVE
                    if _drawdown_check(sub, f_state.equity, opens):
                        out["stopped" if opens else "would_stop"] = out.get("stopped" if opens else "would_stop", 0) + 1
                        if opens or not closes:
                            continue
                    if closes:   # closes that failed earlier: the follower must not be left holding the trade
                        for ev in sub.events.filter(action="close", executed=False, follower_lots__gt=0).exclude(result="follower position not found"):
                            opener = _opener(sub, ev.master_position)
                            if opener:
                                _close(svc, sub, ev, opener, out)
                    new = [d for d in deals if d.ticket > sub.last_master_deal and d.action in (0, 1)]
                    for d in new:
                        side = "buy" if d.action == 0 else "sell"
                        if d.entry == 0:  # master opened
                            lots = _follower_lots(sub, d.volume_lots, master_state.equity, f_state.equity)
                            ev, created = CopyEvent.objects.get_or_create(subscription=sub, master_deal=d.ticket, action="open", defaults={
                                "symbol": d.symbol, "side": side, "master_lots": d.volume_lots, "follower_lots": lots, "master_position": d.position_id})
                            if not created:
                                out["skipped"] += 1
                            elif lots <= 0:
                                ev.result = "size below 0.01 lot"
                                ev.save()
                                out["skipped"] += 1
                                if may_open:
                                    alerts.notice(sub.client, f"A {d.symbol} trade from {strategy.name} was not copied: at your settings and equity its size is below 0.01 lot.", sub.account)
                            elif server_now - d.time > MAX_OPEN_AGE:
                                ev.result = "too old to copy"
                                ev.save()
                                out["skipped"] += 1
                            else:
                                try:
                                    symbol = svc.match_symbol(d.symbol, sub.account.login)   # account types name symbols differently
                                    named = f" as {symbol}" if symbol != d.symbol else ""
                                    if may_open:
                                        ev.follower_ticket = svc.open_position(sub.account.login, symbol, side, lots, comment=f"copy:{d.position_id or d.ticket}")
                                        ev.executed, ev.result = True, "opened" + named
                                        out["opened"] += 1
                                        alerts.trade(sub.client, f"Copied from {strategy.name}: {side.upper()} {lots:g} {symbol}.", sub.account)
                                    else:
                                        ev.result = ("trader paused" if opens else "copying is off") + named
                                except ManagerServiceError as exc:
                                    ev.result = str(exc)[:255]
                                    out["errors"] += 1
                                    if may_open:
                                        alerts.notice(sub.client, f"A {side.upper()} {d.symbol} trade from {strategy.name} could not be copied to your account.", sub.account)
                                        alerts.failed(sub, f"{side.upper()} {lots:g} {d.symbol} from {strategy.name}: {ev.result}")
                                ev.save()
                        else:  # master closed (fully or partly): close the follower position opened for that master position
                            opener = _opener(sub, d.position_id)
                            ev, created = CopyEvent.objects.get_or_create(subscription=sub, master_deal=d.ticket, action="close", defaults={
                                "symbol": d.symbol, "side": side, "master_lots": d.volume_lots, "follower_lots": opener.follower_lots if opener else 0.0,
                                "master_position": d.position_id})
                            if not created:
                                out["skipped"] += 1
                            elif opener is None:
                                ev.result = "no follower position to close"
                                ev.save()
                                out["skipped"] += 1
                            elif closes:
                                _close(svc, sub, ev, opener, out)
                            else:
                                ev.result = "copying is off"
                                ev.save()
                        sub.last_master_deal = max(sub.last_master_deal, d.ticket)
                    sub.save(update_fields=["last_master_deal"])
    except ManagerServiceError as exc:
        out["error"] = str(exc)
