from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from clients.decorators import client_required, staff_required
from clients.models import log, TradingAccount
from clients.services import AccountRuleError, attach_existing_login
from core.decorators import money_role_required, role_required
from core.parsing import safe_int
from mt5.manager_service import ManagerServiceError, get_manager_service

from core.models import Setting

from . import alerts
from .copier import running, switched_on
from .models import Contest, ContestEntry, CopyEvent, PammFund, PammInvestment, Strategy, Subscription, FeeSettlement
from .services import (create_strategy, follow, invest, join_contest, pay_prizes, redeem, refresh_contest, refresh_strategy_stats, settle_fees,
                       unfollow, update_nav)

ContestFormSet = forms.modelformset_factory(Contest, fields=["name", "description", "starts_at", "ends_at", "account_kind", "min_equity", "entry_fee", "max_participants",
                                                              "one_entry_per_client", "kyc_required", "min_trades", "max_drawdown_pct", "ranking", "prize_text", "prize_amounts",
                                                              "prize_form", "auto_pay_prizes", "rules", "status"],
                                            extra=1, can_delete=True,
                                            widgets={"description": forms.Textarea(attrs={"rows": 2, "cols": 28}),
                                                     "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
                                                     "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}), "rules": forms.Textarea(attrs={"rows": 2, "cols": 28}),
                                                     "prize_text": forms.TextInput(attrs={"size": 18}), "prize_amounts": forms.TextInput(attrs={"size": 12}), "name": forms.TextInput(attrs={"size": 14})})


def _dec(v, default="0"):
    try:
        d = Decimal(str(v or default))
    except InvalidOperation:
        return Decimal(default)
    return d if d.is_finite() and abs(d) < 10 ** 10 else Decimal(default)     # not NaN, infinity or a number too big to store


def _commission(value, default: str) -> Decimal:
    pct = _dec(value, default)
    if not 0 <= pct <= 100:
        raise AccountRuleError("The commission must be between 0 and 100 percent.")
    return pct


def _stale(ts, minutes=5):
    return ts is None or (timezone.now() - ts).total_seconds() > minutes * 60


# ------------------------------------------------------------------ competitions

@client_required
def contests(request):
    client = request.client
    active = Contest.objects.exclude(status="draft")
    if request.method == "POST":
        contest = get_object_or_404(Contest, pk=safe_int(request.POST.get("contest_id"), 0))
        account = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client)
        try:
            join_contest(contest, client, account, nickname=request.POST.get("nickname", ""), request=request)
            messages.success(request, f"You joined {contest.name} with account {account.login}.")
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
        return redirect("client_contests")
    mine = {e.contest_id: e for e in client.contest_entries.select_related("contest")}
    return render(request, "trading/contests.html", {"contests": active, "mine": mine, "accounts": client.accounts.filter(status="active")})


def _leaderboard_ctx(contest):
    if contest.status != "finished" and _stale(contest.entries.order_by("-last_updated").values_list("last_updated", flat=True).first()):
        refresh_contest(contest)
    return {"contest": contest, "rows": contest.leaderboard()}


@client_required
def leaderboard(request, pk):
    contest = get_object_or_404(Contest.objects.exclude(status=Contest.Status.DRAFT), pk=pk)
    ctx = _leaderboard_ctx(contest)
    ctx["my_entry_ids"] = set(request.client.contest_entries.values_list("pk", flat=True))
    return render(request, "trading/leaderboard.html", ctx)


@staff_required
def staff_contests(request):
    if request.method == "POST" and request.POST.get("action") == "refresh":
        for c in Contest.objects.exclude(status="finished"):
            refresh_contest(c)
        messages.success(request, "Leaderboards refreshed.")
        return redirect("staff_contests")
    if request.method == "POST" and request.POST.get("action") == "pay":
        c = get_object_or_404(Contest, pk=safe_int(request.POST.get("contest_id"), 0))
        refresh_contest(c)
        paid = pay_prizes(c, actor=request.user, request=request)
        messages.success(request, f"{c.name}: {len(paid)} prize(s) paid." if paid else f"{c.name}: nothing paid (already paid, no prize amounts or no qualified winner).")
        return redirect("staff_contests")
    return render(request, "trading/staff_contests.html", {"contests": Contest.objects.all()})


@staff_required
def staff_leaderboard(request, pk):
    contest = get_object_or_404(Contest, pk=pk)
    ctx = _leaderboard_ctx(contest)
    ctx["staff_view"] = True
    return render(request, "trading/leaderboard.html", ctx)


@role_required("Owner")
def contest_settings(request):
    if request.method == "POST":
        fs = ContestFormSet(request.POST, queryset=Contest.objects.all())
        if fs.is_valid():
            fs.save()
            messages.success(request, "Competitions saved.")
            return redirect("contest_settings")
    else:
        fs = ContestFormSet(queryset=Contest.objects.all())
    return render(request, "sales/formset.html", {"formset": fs, "title": "Competitions",
                  "help_text": "Ranking: return %, profit or equity since joining, net of deposits and withdrawals made through the CRM. Entry fee is taken from the joining account. "
                               "Min trades and max drawdown decide who qualifies for a prize. Prize amounts (1000,500,250) are paid per place as bonus or credit when the competition finishes "
                               "(automatically, or with Pay prizes on the Competitions page). Leaderboards refresh from MT5 when viewed or with the Refresh button."})


# ------------------------------------------------------------------ social trading

@client_required
def strategies(request):
    client = request.client
    if _stale(Strategy.objects.order_by("-stats_updated").values_list("stats_updated", flat=True).first(), 15):
        refresh_strategy_stats()
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "follow":
                s = get_object_or_404(Strategy, pk=safe_int(request.POST.get("strategy_id"), 0), status="active", public=True)
                acc = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client)
                follow(s, client, acc, mode=request.POST.get("mode", "equity"), ratio=_dec(request.POST.get("ratio"), "1"),
                       max_lot=_dec(request.POST.get("max_lot"), "5"), max_drawdown_pct=_dec(request.POST.get("max_drawdown"), "0"),
                       fixed_lot=_dec(request.POST.get("fixed_lot"), "0.01"), risk_pct=_dec(request.POST.get("risk_pct"), "100"),
                       min_lot_floor=request.POST.get("min_lot_floor") == "on", request=request)
                messages.success(request, f"Account {acc.login} now copies {s.name}.")
            elif action == "unfollow":
                sub = get_object_or_404(Subscription, pk=safe_int(request.POST.get("subscription_id"), 0), client=client)
                unfollow(sub, actor=request.user, request=request)
                messages.success(request, "Copying stopped. Open positions stay open; close them yourself if you wish.")
            elif action == "lower_fee":
                s = get_object_or_404(Strategy, pk=safe_int(request.POST.get("strategy_id"), 0), client=client)
                new_fee = _commission(request.POST.get("fee"), str(s.performance_fee_pct))
                if new_fee >= s.performance_fee_pct:
                    raise AccountRuleError("You can lower your commission here. To raise it, contact us: followers have agreed to the current one.")
                old_fee, s.performance_fee_pct = s.performance_fee_pct, new_fee
                s.save(update_fields=["performance_fee_pct"])
                log("strategy_terms_changed", actor=request.user, client=client, account=s.account, request=request, detail=f"{s.name}: commission {new_fee}% (trader lowered it from {old_fee}%)")
                text = f"The commission of {s.name} is now {new_fee}% of profit (it was {old_fee}%), from the next collection."
                for sub in s.subscriptions.filter(status="active").select_related("client", "account"):
                    alerts.notice(sub.client, text, sub.account)
                messages.success(request, f"Your commission is now {new_fee}% of your followers' profit.")
            elif action == "create":
                acc = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client)
                create_strategy(client, acc, name=request.POST.get("name", ""), description=request.POST.get("description", ""),
                                fee_pct=_commission(request.POST.get("fee"), "20"), request=request,
                                min_follow_equity=_dec(request.POST.get("min_follow_equity"), "100"), max_followers=safe_int(request.POST.get("max_followers"), 0, 0),
                                risk_level=request.POST.get("risk_level") if request.POST.get("risk_level") in ("low", "medium", "high") else "medium",
                                display_name=request.POST.get("display_name", "").strip()[:40], style=request.POST.get("style") if request.POST.get("style") in ("scalper", "day", "swing", "position") else "",
                                terms=request.POST.get("terms", "")[:500])
                messages.success(request, "Strategy submitted. It appears to others once approved.")
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
        return redirect("client_strategies")
    my_subs = client.subscriptions.select_related("strategy", "account").order_by("-started_at")
    accounts = client.accounts.filter(kind="live", status="active")
    mine = client.strategies.select_related("account")
    return render(request, "trading/strategies.html", {
        # an account that is a strategy, or copies someone, cannot be offered
        "free_accounts": accounts.filter(strategy__isnull=True).exclude(subscriptions__status="active"),
        "verified": client.kyc_approved,
        "copying_off": not switched_on() and (bool(mine) or any(s.status == "active" for s in my_subs)),
        "strategies": _cards(Strategy.objects.filter(status="active", public=True).select_related("account", "client__user"), client, my_subs),
        "my_subs": my_subs,
        "my_strategies": mine,
        "accounts": accounts,
        "updated": Strategy.objects.exclude(stats_updated=None).order_by("-stats_updated").values_list("stats_updated", flat=True).first(),
    })


def _spark(curve, width=400, height=90, pad=6):
    """The small return chart as two SVG paths (the line and the filled area under it)."""
    if len(curve) < 2:
        return None
    lo, hi = min(curve), max(curve)
    span = (hi - lo) or 1.0
    pts = [(pad + i * (width - 2 * pad) / (len(curve) - 1), pad + (hi - v) / span * (height - 2 * pad)) for i, v in enumerate(curve)]
    line = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return {"line": line, "area": f"{line} L{pts[-1][0]:.1f},{height} L{pts[0][0]:.1f},{height} Z", "up": curve[-1] >= curve[0]}


def _cards(queryset, client, my_subs):
    """Traders for the list: ranked ones first (best return first, with their rank), then the rest. Adds what the page needs to each."""
    copying = {s.strategy_id for s in my_subs if s.status == "active"}
    items = list(queryset)
    ranked = sorted((s for s in items if s.ranked), key=lambda s: -s.stat_return_total)
    rest = sorted((s for s in items if not s.ranked), key=lambda s: s.trader_name.lower())
    for number, s in enumerate(ranked, 1):
        s.rank = number
    for s in ranked + rest:
        s.spark, s.copying, s.mine = _spark(s.stat_curve or []), s.pk in copying, s.client_id == client.pk
    return ranked + rest


@client_required
def strategy_detail(request, pk):
    s = get_object_or_404(Strategy.objects.select_related("account", "client__user"), pk=pk, status="active", public=True)
    client = request.client
    my_subs = client.subscriptions.select_related("strategy", "account")
    card = _cards([s], client, my_subs)[0]
    if card.ranked:
        card.rank = 1 + sum(1 for o in Strategy.objects.filter(status="active", public=True, stat_trades_90d__gte=Strategy.MIN_TRADES_TO_RANK).exclude(stat_return_total=None)
                            if o.stat_return_total > card.stat_return_total)
    return render(request, "trading/strategy_detail.html", {"s": card, "accounts": client.accounts.filter(kind="live", status="active"), "strategies": [card]})


@money_role_required
def staff_strategies(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("approve", "pause"):
            s = get_object_or_404(Strategy, pk=safe_int(request.POST.get("strategy_id"), 0))
            before = s.status
            s.status = Strategy.Status.ACTIVE if action == "approve" else Strategy.Status.PAUSED
            s.save(update_fields=["status"])
            if s.status != before:
                log("strategy_" + ("approved" if action == "approve" else "paused"), actor=request.user, client=s.client, account=s.account, request=request, detail=s.name)
                alerts.notice(s.client, f"Your strategy {s.name} is approved and listed for others to copy." if action == "approve"
                              else f"Your strategy {s.name} is paused: no new trades are copied from it.", s.account)
            if action == "approve":
                refresh_strategy_stats()        # the list shows its figures at once
            messages.success(request, f"{s.name}: {s.get_status_display()}.")
        elif action == "terms":
            s = get_object_or_404(Strategy, pk=safe_int(request.POST.get("strategy_id"), 0))
            old_fee = s.performance_fee_pct
            try:
                s.performance_fee_pct = _commission(request.POST.get("fee"), str(s.performance_fee_pct))
            except AccountRuleError as exc:
                messages.error(request, str(exc))
                return redirect("staff_strategies")
            s.min_follow_equity = _dec(request.POST.get("min_follow_equity"), str(s.min_follow_equity))
            s.broker_share_pct = _dec(request.POST.get("broker_share_pct"), str(s.broker_share_pct)); s.max_followers = safe_int(request.POST.get("max_followers"), s.max_followers, 0)
            s.risk_level = request.POST.get("risk_level") if request.POST.get("risk_level") in ("low", "medium", "high") else s.risk_level
            s.public = request.POST.get("public") == "on"; s.terms = request.POST.get("terms", "")[:500]
            s.save()
            log("strategy_terms_changed", actor=request.user, client=s.client, account=s.account, request=request, detail=f"{s.name}: commission {s.performance_fee_pct}%")
            if s.performance_fee_pct != old_fee:
                text = f"The commission of {s.name} is now {s.performance_fee_pct}% of profit (it was {old_fee}%), from the next collection."
                alerts.notice(s.client, text, s.account)
                for sub in s.subscriptions.filter(status="active").select_related("client", "account"):
                    alerts.notice(sub.client, text, sub.account)
            messages.success(request, f"{s.name}: terms saved.")
        elif action in ("copying_on", "copying_off"):
            Setting.set("copier_on", "1" if action == "copying_on" else "0")
            log("settings_changed", actor=request.user, request=request, detail=f"copy trading {action[8:]}")
            messages.success(request, "Copying is on: trades are copied within a few seconds." if action == "copying_on"
                             else "Copying is off: no new trades are copied. Trades already copied still close with the trader.")
        elif action == "settle":
            res = settle_fees(actor=request.user)
            messages.success(request, f"Settled {sum(1 for s in res if s.ok)} subscription(s), fees {sum(s.fee for s in res)}.")
        elif action == "stats":
            messages.success(request, f"{refresh_strategy_stats()} strategies refreshed.")
        return redirect("staff_strategies")
    strategies = list(Strategy.objects.select_related("account", "client__user"))
    ranked = sorted((s for s in strategies if s.ranked and s.status == "active"), key=lambda s: -s.stat_return_total)
    for number, s in enumerate(ranked, 1):
        s.rank = number                         # the same rank the clients see
    for s in strategies:
        s.spark = _spark(s.stat_curve or [])    # only for the list at the top: no change to the data
    strategies = ranked + sorted((s for s in strategies if s not in ranked), key=lambda s: (s.status != "active", s.trader_name.lower()))
    return render(request, "trading/staff_strategies.html", {
        "strategies": strategies,
        "subs": Subscription.objects.select_related("strategy", "account", "client__user")[:200],
        "events": CopyEvent.objects.select_related("subscription__account")[:100],
        "problems": FeeSettlement.objects.exclude(error="").select_related("subscription__account", "subscription__strategy").order_by("-created_at")[:20],
        "on": switched_on(), "forced": switched_on() and Setting.get("copier_on") != "1", "engine_missing": switched_on() and not running(),
    })


# ------------------------------------------------------------------ PAMM

@client_required
def pamm(request):
    client = request.client
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "invest":
                fund = get_object_or_404(PammFund, pk=safe_int(request.POST.get("fund_id"), 0), status="open")
                acc = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client)
                inv = invest(fund, client, acc, _dec(request.POST.get("amount")), request=request)
                messages.success(request, f"Invested {inv.amount} in {fund.name} ({inv.units} units at NAV {inv.nav_in:.4f}).")
            elif action == "redeem":
                inv = get_object_or_404(PammInvestment, pk=safe_int(request.POST.get("investment_id"), 0), client=client, status="active")
                inv = redeem(inv, actor=request.user, request=request)
                messages.success(request, f"Redeemed {inv.redeemed_amount} to account {inv.source_account.login} (fee {inv.redeemed_fee}).")
            elif action == "create":
                acc = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client, kind="live")
                if hasattr(acc, "pamm_fund"):
                    raise AccountRuleError("This account already runs a fund.")
                fund = PammFund.objects.create(manager=client, master_account=acc, name=request.POST.get("name", "")[:60],
                                        description=request.POST.get("description", "")[:2000], performance_fee_pct=_commission(request.POST.get("fee"), "20"),
                                        min_investment=_dec(request.POST.get("min_investment"), "100"),
                                        lockin_days=safe_int(request.POST.get("lockin_days"), 0, 0), terms=request.POST.get("terms", "")[:500])
                log("pamm_applied", actor=request.user, client=client, account=acc, request=request, detail=fund.name)
                messages.success(request, "Fund submitted for approval.")
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
        return redirect("client_pamm")
    funds = PammFund.objects.filter(status="open").select_related("master_account", "manager__user")
    for f in funds:
        if _stale(f.nav_updated, 15):
            try:
                update_nav(f)
            except ManagerServiceError:
                pass
    mine = []
    for i in client.pamm_investments.select_related("fund", "source_account"):
        value = (i.units * Decimal(str(i.fund.last_nav))).quantize(Decimal("0.01")) if i.status == "active" else i.redeemed_amount
        until = i.created_at + timezone.timedelta(days=i.fund.lockin_days) if i.fund.lockin_days else None
        mine.append({"i": i, "value": value, "profit": value - i.amount if value is not None else None,
                     "locked_until": until if until and until > timezone.now() and i.status == "active" else None})
    return render(request, "trading/pamm.html", {
        "funds": [_fund_view(f) for f in funds], "mine": mine, "my_funds": client.pamm_funds.select_related("master_account"),
        "accounts": client.accounts.filter(kind="live", status="active"),
    })


def _fund_view(fund: PammFund) -> dict:
    """The figures an admin or investor wants: value now, return since the start, investors' and manager's share."""
    from .pamm_guard import investor_units, manager_value
    nav = fund.last_nav or 1.0
    active = fund.investments.filter(status="active")
    return {"fund": fund, "nav": nav, "change": (nav - 1) * 100, "investors": active.values("client").distinct().count(),
            "invested": sum((i.amount for i in active), Decimal("0")), "investors_value": (investor_units(fund) * Decimal(str(nav))).quantize(Decimal("0.01")),
            "manager_value": manager_value(fund, nav)}


def _refresh(fund: PammFund) -> None:
    if _stale(fund.nav_updated, 5):
        try:
            update_nav(fund)
        except ManagerServiceError:
            pass


def _connect_for_fund(manager, login: int, request) -> TradingAccount:
    """An account already on MT5, by its number: use it if it is the manager's, attach it if the CRM does not have it yet."""
    if login <= 0:
        raise AccountRuleError("Type the MT5 account number.")
    account = TradingAccount.objects.filter(login=login).select_related("client__user").first()
    if account is None:
        with get_manager_service() as svc:
            info = svc.user_info(login)
        if info is None:
            raise AccountRuleError(f"MT5 has no account {login}.")
        if info.group.lower().startswith(("demo", "coverage", "manager")):
            raise AccountRuleError(f"{login} is in the group {info.group}, which is not a real client account.")
        account = attach_existing_login(manager, info, actor=request.user, request=request)
    if account.client_id != manager.pk:
        raise AccountRuleError(f"{login} belongs to {account.client}. Choose that person as the manager.")
    if account.kind != "live" or account.status != "active":
        raise AccountRuleError("Only an active real account can run a fund.")
    return account


@money_role_required
def staff_pamm(request):
    """All funds, and a one-form way to create a new one."""
    from clients.models import Client, log
    from clients.services import open_account
    from mt5.models import MAX_LEVERAGE, LeverageOption
    from clients.models import openable_mappings
    if request.method == "POST" and request.POST.get("action") == "create":
        try:
            manager = Client.objects.filter(pk=safe_int(request.POST.get("manager"), 0)).first()
            name = request.POST.get("name", "").strip()[:60]
            if manager is None or not name:
                raise AccountRuleError("Choose the manager and give the fund a name.")
            terms = {"performance_fee_pct": _commission(request.POST.get("fee"), "20"),
                     "min_investment": _dec(request.POST.get("min_investment"), "100"), "max_fund_equity": _dec(request.POST.get("max_fund_equity"), "0"),
                     "lockin_days": safe_int(request.POST.get("lockin_days"), 0, 0), "description": request.POST.get("description", "")[:2000]}
            created = None
            if request.POST.get("account") == "new":
                mapping = openable_mappings("live").filter(pk=safe_int(request.POST.get("mapping"), 0)).first()
                leverage = LeverageOption.objects.filter(pk=safe_int(request.POST.get("leverage"), 0), active=True, value__lte=MAX_LEVERAGE).first()
                if mapping is None or leverage is None:
                    raise AccountRuleError("Choose the account type and leverage for the new account.")
                account, created = open_account(manager, mapping, leverage, "live", actor=request.user, request=request)
            elif request.POST.get("account") == "mt5":
                account = _connect_for_fund(manager, safe_int(request.POST.get("login"), 0), request)
                if hasattr(account, "pamm_fund"):
                    raise AccountRuleError("That account already runs a fund.")
            else:
                account = TradingAccount.objects.filter(pk=safe_int(request.POST.get("account"), 0), client=manager, kind="live", status="active").first()
                if account is None:
                    raise AccountRuleError("Choose one of the manager's own live accounts, or open a new one.")
                if hasattr(account, "pamm_fund"):
                    raise AccountRuleError("That account already runs a fund.")
            fund = PammFund.objects.create(manager=manager, master_account=account, name=name, status=PammFund.Status.OPEN, **terms)
            log("pamm_fund_created", actor=request.user, client=manager, account=account, request=request, detail=name)
            _refresh(fund)
            if created:
                request.session["pamm_creds"] = {"fund": fund.pk, "login": created.login, "master": created.master_password, "investor": created.investor_password}
            messages.success(request, f"{name} is created and open to investors.")
            return redirect("staff_pamm_fund", pk=fund.pk)
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
        return redirect("staff_pamm")
    funds = list(PammFund.objects.select_related("master_account", "manager__user"))
    for f in funds:
        if f.status == "open":
            _refresh(f)
    managers = Client.objects.filter(kyc_status="approved").select_related("user").prefetch_related("accounts")
    return render(request, "trading/staff_pamm.html", {
        "funds": [_fund_view(f) for f in funds], "managers": managers,
        "accounts": TradingAccount.objects.filter(kind="live", status="active", client__in=managers, pamm_fund__isnull=True).select_related("client__user"),
        "mappings": openable_mappings("live"), "leverages": LeverageOption.objects.filter(active=True, value__lte=MAX_LEVERAGE)})


@money_role_required
def staff_pamm_fund(request, pk):
    """One fund: its investors, putting money in or paying it out for them, and its terms."""
    from clients.models import Client, log
    fund = get_object_or_404(PammFund.objects.select_related("master_account", "manager__user"), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action in ("open", "close"):
                fund.status = PammFund.Status.OPEN if action == "open" else PammFund.Status.CLOSED
                fund.save(update_fields=["status"])
                log("pamm_fund_" + action, actor=request.user, client=fund.manager, request=request, detail=fund.name)
                messages.success(request, f"{fund.name}: {fund.get_status_display()}.")
            elif action == "terms":
                fund.performance_fee_pct = _commission(request.POST.get("fee"), str(fund.performance_fee_pct))
                fund.min_investment = _dec(request.POST.get("min_investment"), str(fund.min_investment))
                fund.max_fund_equity = _dec(request.POST.get("max_fund_equity"), str(fund.max_fund_equity))
                fund.lockin_days = safe_int(request.POST.get("lockin_days"), fund.lockin_days, 0)
                fund.terms = request.POST.get("terms", "")[:500]
                fund.save(update_fields=["performance_fee_pct", "min_investment", "max_fund_equity", "lockin_days", "terms"])
                log("pamm_terms_changed", actor=request.user, client=fund.manager, request=request, detail=fund.name)
                messages.success(request, "Terms saved.")
            elif action == "add":
                source = TradingAccount.objects.filter(pk=safe_int(request.POST.get("account"), 0), kind="live", status="active").select_related("client").first()
                if source is None or source.pk == fund.master_account_id:
                    raise AccountRuleError("Choose the investor's account.")
                inv = invest(fund, source.client, source, _dec(request.POST.get("amount")), actor=request.user, request=request)
                messages.success(request, f"{inv.amount} from {source.login} is now in the fund.")
            elif action == "payout":
                inv = get_object_or_404(PammInvestment, pk=safe_int(request.POST.get("investment"), 0), fund=fund, status="active")
                inv = redeem(inv, actor=request.user, request=request)
                messages.success(request, f"Paid {inv.redeemed_amount} back to {inv.source_account.login} (manager's fee {inv.redeemed_fee}).")
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
        return redirect("staff_pamm_fund", pk=pk)
    _refresh(fund)
    view = _fund_view(fund)
    investments = []
    for i in fund.investments.select_related("client__user", "source_account"):
        value = (i.units * Decimal(str(view["nav"]))).quantize(Decimal("0.01")) if i.status == "active" else i.redeemed_amount
        investments.append({"i": i, "value": value, "profit": value - i.amount if value is not None else None})
    creds = request.session.get("pamm_creds")
    if creds and creds.get("fund") == fund.pk:
        request.session.pop("pamm_creds")
        log("credentials_shown", actor=request.user, client=fund.manager, account=fund.master_account, request=request, detail="shown to staff once")
    else:
        creds = None
    return render(request, "trading/staff_pamm_fund.html", {
        **view, "investments": investments, "creds": creds,
        "accounts": TradingAccount.objects.filter(kind="live", status="active").exclude(pk=fund.master_account_id).select_related("client__user")})

