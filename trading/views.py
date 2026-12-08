from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from clients.decorators import client_required, staff_required
from clients.models import log, TradingAccount
from clients.services import AccountRuleError
from core.decorators import money_role_required, role_required
from core.parsing import safe_int
from mt5.manager_service import ManagerServiceError

from core.models import Setting

from .copier import switched_on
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
        return Decimal(str(v or default))
    except InvalidOperation:
        return Decimal(default)


def _stale(ts, minutes=5):
    return ts is None or (timezone.now() - ts).total_seconds() > minutes * 60


# ------------------------------------------------------------------ competitions

@client_required
def contests(request):
    client = request.client
    active = Contest.objects.exclude(status="draft")
    if request.method == "POST":
        contest = get_object_or_404(Contest, pk=request.POST.get("contest_id"))
        account = get_object_or_404(TradingAccount, pk=request.POST.get("account_id"), client=client)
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
    contest = get_object_or_404(Contest, pk=pk)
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
        c = get_object_or_404(Contest, pk=request.POST.get("contest_id"))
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
                s = get_object_or_404(Strategy, pk=request.POST.get("strategy_id"), status="active", public=True)
                acc = get_object_or_404(TradingAccount, pk=request.POST.get("account_id"), client=client)
                follow(s, client, acc, mode=request.POST.get("mode", "equity"), ratio=_dec(request.POST.get("ratio"), "1"),
                       max_lot=_dec(request.POST.get("max_lot"), "5"), max_drawdown_pct=_dec(request.POST.get("max_drawdown"), "0"), request=request)
                messages.success(request, f"Account {acc.login} now copies {s.name}.")
            elif action == "unfollow":
                sub = get_object_or_404(Subscription, pk=request.POST.get("subscription_id"), client=client)
                unfollow(sub, actor=request.user, request=request)
                messages.success(request, "Copying stopped. Open positions stay open; close them yourself if you wish.")
            elif action == "create":
                acc = get_object_or_404(TradingAccount, pk=request.POST.get("account_id"), client=client)
                create_strategy(client, acc, name=request.POST.get("name", ""), description=request.POST.get("description", ""),
                                fee_pct=_dec(request.POST.get("fee"), "20"), request=request,
                                subscription_fee=_dec(request.POST.get("subscription_fee"), "0"), fee_per_lot=_dec(request.POST.get("fee_per_lot"), "0"),
                                min_follow_equity=_dec(request.POST.get("min_follow_equity"), "100"), max_followers=safe_int(request.POST.get("max_followers"), 0, 0),
                                risk_level=request.POST.get("risk_level") if request.POST.get("risk_level") in ("low", "medium", "high") else "medium",
                                terms=request.POST.get("terms", "")[:500])
                messages.success(request, "Strategy submitted. It appears to others once approved.")
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
        return redirect("client_strategies")
    return render(request, "trading/strategies.html", {
        "strategies": Strategy.objects.filter(status="active", public=True).select_related("account", "client__user"),
        "my_subs": client.subscriptions.select_related("strategy", "account").order_by("-started_at"),
        "my_strategies": client.strategies.select_related("account"),
        "accounts": client.accounts.filter(kind="live", status="active"),
    })


@money_role_required
def staff_strategies(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("approve", "pause"):
            s = get_object_or_404(Strategy, pk=request.POST.get("strategy_id"))
            s.status = Strategy.Status.ACTIVE if action == "approve" else Strategy.Status.PAUSED
            s.save(update_fields=["status"])
            messages.success(request, f"{s.name}: {s.get_status_display()}.")
        elif action == "terms":
            s = get_object_or_404(Strategy, pk=request.POST.get("strategy_id"))
            s.performance_fee_pct = _dec(request.POST.get("fee"), str(s.performance_fee_pct)); s.subscription_fee = _dec(request.POST.get("subscription_fee"), str(s.subscription_fee))
            s.fee_per_lot = _dec(request.POST.get("fee_per_lot"), str(s.fee_per_lot)); s.min_follow_equity = _dec(request.POST.get("min_follow_equity"), str(s.min_follow_equity))
            s.broker_share_pct = _dec(request.POST.get("broker_share_pct"), str(s.broker_share_pct)); s.max_followers = safe_int(request.POST.get("max_followers"), s.max_followers, 0)
            s.risk_level = request.POST.get("risk_level") if request.POST.get("risk_level") in ("low", "medium", "high") else s.risk_level
            s.high_water_mark = request.POST.get("high_water_mark") == "on"; s.public = request.POST.get("public") == "on"; s.terms = request.POST.get("terms", "")[:500]
            s.save()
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
    return render(request, "trading/staff_strategies.html", {
        "strategies": Strategy.objects.select_related("account", "client__user"),
        "subs": Subscription.objects.select_related("strategy", "account", "client__user")[:200],
        "events": CopyEvent.objects.select_related("subscription__account")[:100],
        "problems": FeeSettlement.objects.exclude(error="").select_related("subscription__account", "subscription__strategy").order_by("-created_at")[:20],
        "on": switched_on(), "forced": switched_on() and Setting.get("copier_on") != "1",
    })


# ------------------------------------------------------------------ PAMM

@client_required
def pamm(request):
    client = request.client
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "invest":
                fund = get_object_or_404(PammFund, pk=request.POST.get("fund_id"), status="open")
                acc = get_object_or_404(TradingAccount, pk=request.POST.get("account_id"), client=client)
                inv = invest(fund, client, acc, _dec(request.POST.get("amount")), request=request)
                messages.success(request, f"Invested {inv.amount} in {fund.name} ({inv.units} units at NAV {inv.nav_in:.4f}).")
            elif action == "redeem":
                inv = get_object_or_404(PammInvestment, pk=request.POST.get("investment_id"), client=client, status="active")
                inv = redeem(inv, actor=request.user, request=request)
                messages.success(request, f"Redeemed {inv.redeemed_amount} to account {inv.source_account.login} (fee {inv.redeemed_fee}).")
            elif action == "create":
                acc = get_object_or_404(TradingAccount, pk=request.POST.get("account_id"), client=client, kind="live")
                if hasattr(acc, "pamm_fund"):
                    raise AccountRuleError("This account already runs a fund.")
                PammFund.objects.create(manager=client, master_account=acc, name=request.POST.get("name", "")[:60],
                                        description=request.POST.get("description", "")[:2000], performance_fee_pct=_dec(request.POST.get("fee"), "20"),
                                        min_investment=_dec(request.POST.get("min_investment"), "100"), management_fee_pct=_dec(request.POST.get("mgmt_fee"), "0"),
                                        lockin_days=safe_int(request.POST.get("lockin_days"), 0, 0), terms=request.POST.get("terms", "")[:500])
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


@money_role_required
def staff_pamm(request):
    """All funds, and a one-form way to create a new one."""
    from clients.models import Client, log
    from clients.services import open_account
    from mt5.models import LeverageOption
    from clients.models import openable_mappings
    if request.method == "POST" and request.POST.get("action") == "create":
        try:
            manager = Client.objects.filter(pk=safe_int(request.POST.get("manager"), 0)).first()
            name = request.POST.get("name", "").strip()[:60]
            if manager is None or not name:
                raise AccountRuleError("Choose the manager and give the fund a name.")
            terms = {"performance_fee_pct": _dec(request.POST.get("fee"), "20"), "management_fee_pct": _dec(request.POST.get("mgmt_fee"), "0"),
                     "min_investment": _dec(request.POST.get("min_investment"), "100"), "max_fund_equity": _dec(request.POST.get("max_fund_equity"), "0"),
                     "lockin_days": safe_int(request.POST.get("lockin_days"), 0, 0), "description": request.POST.get("description", "")[:2000]}
            if not (0 <= terms["performance_fee_pct"] <= 100 and 0 <= terms["management_fee_pct"] <= 100):
                raise AccountRuleError("Fees must be between 0 and 100 percent.")
            created = None
            if request.POST.get("account") == "new":
                mapping = openable_mappings("live").filter(pk=safe_int(request.POST.get("mapping"), 0)).first()
                leverage = LeverageOption.objects.filter(pk=safe_int(request.POST.get("leverage"), 0), active=True).first()
                if mapping is None or leverage is None:
                    raise AccountRuleError("Choose the account type and leverage for the new account.")
                account, created = open_account(manager, mapping, leverage, "live", actor=request.user, request=request)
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
        "mappings": openable_mappings("live"), "leverages": LeverageOption.objects.filter(active=True)})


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
                fee, mgmt = _dec(request.POST.get("fee"), str(fund.performance_fee_pct)), _dec(request.POST.get("mgmt_fee"), str(fund.management_fee_pct))
                if not (0 <= fee <= 100 and 0 <= mgmt <= 100):
                    raise AccountRuleError("Fees must be between 0 and 100 percent.")
                fund.performance_fee_pct, fund.management_fee_pct = fee, mgmt
                fund.min_investment = _dec(request.POST.get("min_investment"), str(fund.min_investment))
                fund.max_fund_equity = _dec(request.POST.get("max_fund_equity"), str(fund.max_fund_equity))
                fund.lockin_days = safe_int(request.POST.get("lockin_days"), fund.lockin_days, 0)
                fund.terms = request.POST.get("terms", "")[:500]
                fund.save(update_fields=["performance_fee_pct", "management_fee_pct", "min_investment", "max_fund_equity", "lockin_days", "terms"])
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

