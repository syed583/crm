"""Daily, weekly and monthly account statements, emailed to clients.

Figures come from MT5: the balance at the start and end of the period, closed trades, money in and out, credit and
bonus, and what is open now. Days are the MT5 server's days. Only real accounts are included, never passwords.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone as dt_tz

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

from core.models import Setting
from core.parsing import safe_int
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import Client, StatementLog, TradingAccount, log

KINDS = ("daily", "weekly", "monthly")
MAX_PER_RUN = 100
MAX_TRADES = 50


def email_ready() -> bool:
    return not settings.MAILERS["default"]["BACKEND"].endswith("console.EmailBackend")


def enabled(kind: str) -> bool:
    return Setting.get(f"statement_{kind}") == "1"


def switch(kind: str, on: bool, today: date | None = None) -> None:
    """Turning a report on starts it from today: no past statements are sent."""
    if on and not enabled(kind):
        Setting.set(f"statement_{kind}_since", (today or date.today()).isoformat())
    Setting.set(f"statement_{kind}", "1" if on else "0")


def period(kind: str, today: date) -> tuple[date, date]:
    """The last finished day, week (Monday to Sunday) or month before `today`."""
    if kind == "daily":
        return today - timedelta(days=1), today - timedelta(days=1)
    if kind == "weekly":
        monday = today - timedelta(days=today.weekday() + 7)
        return monday, monday + timedelta(days=6)
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def label(kind: str, start: date, end: date) -> str:
    if kind == "daily":
        return f"{start:%d %b %Y}"
    if kind == "weekly":
        return f"{start:%d %b} to {end:%d %b %Y}"
    return f"{start:%B %Y}"


def _effect(d) -> float:
    """What a deal changed the balance by (credit does not touch the balance)."""
    return 0.0 if d.action == 3 else d.profit + d.swap + d.commission + d.fee


def collect(svc, accounts: list[TradingAccount], start: date, end: date) -> dict[int, list[dict]]:
    """{client id: [one dict per account]} for the period, with as few server requests as possible."""
    frm, to = calendar.timegm(start.timetuple()), calendar.timegm(end.timetuple()) + 86399
    logins = {a.login: a for a in accounts}
    deals: dict[int, list] = {}
    for d in svc.deals_in_group("*", frm, svc.server_time() + 86400):
        if d.login in logins:
            deals.setdefault(d.login, []).append(d)
    positions: dict[int, list] = {}
    for p in svc.positions_in_group("*"):
        if p.login in logins:
            positions.setdefault(p.login, []).append(p)
    states = svc.account_states(list(logins))
    out: dict[int, list[dict]] = {}
    for login, account in logins.items():
        state = states.get(login)
        if state is None:
            continue
        mine = deals.get(login, [])
        inside = [d for d in mine if frm <= d.time <= to]
        closing = state.balance - sum(_effect(d) for d in mine if d.time > to)
        trades = [{"time": datetime.fromtimestamp(d.time, dt_tz.utc), "symbol": d.symbol, "side": "Buy" if d.action == 1 else "Sell",
                   "lots": d.volume_lots, "price": d.price, "result": d.profit + d.swap + d.commission + d.fee}
                  for d in sorted(inside, key=lambda d: d.time) if d.action in (0, 1) and d.entry in (1, 2, 3)]
        out.setdefault(account.client_id, []).append({
            "login": login, "currency": account.currency,
            "opening": closing - sum(_effect(d) for d in inside), "closing": closing,
            "result": sum(_effect(d) for d in inside if d.action in (0, 1)),
            "money_in": sum(d.profit for d in inside if d.action == 2 and d.profit > 0),
            "money_out": -sum(d.profit for d in inside if d.action == 2 and d.profit < 0),
            "credit": sum(d.profit for d in inside if d.action == 3), "bonus": sum(d.profit for d in inside if d.action == 6),
            "trades": trades[:MAX_TRADES], "more": max(len(trades) - MAX_TRADES, 0), "trade_count": len(trades),
            "open": positions.get(login, []), "balance": state.balance, "equity": state.equity, "credit_now": state.credit,
            "active": bool(inside)})
    return out


def render(client: Client, kind: str, start: date, end: date, rows: list[dict]) -> tuple[str, str, str]:
    company = Setting.get("company_name")
    context = {"client": client, "company": company, "kind": kind, "period": label(kind, start, end),
               "accounts": sorted(rows, key=lambda r: r["login"]), "support_email": Setting.get("support_email")}
    subject = f"{company}: {kind} statement, {context['period']}"
    return subject, render_to_string("email/statement.txt", context), render_to_string("email/statement.html", context)


def deliver(to: str, subject: str, text: str, html: str) -> None:
    message = EmailMultiAlternatives(subject, text, None, [to])
    message.attach_alternative(html, "text/html")
    message.send()


def _accounts(clients, backend: str):
    return list(TradingAccount.objects.filter(client__in=clients, kind="live", status="active", backend=backend))


def build_one(client: Client, kind: str, today: date | None = None) -> tuple[str, str, str] | None:
    """The last finished period for one client, for previewing. None when the client has no real account."""
    with get_manager_service() as svc:
        today = today or datetime.fromtimestamp(svc.server_time(), dt_tz.utc).date()
        start, end = period(kind, today)
        accounts = _accounts([client], svc.backend)
        rows = collect(svc, accounts, start, end).get(client.pk) if accounts else None
    return render(client, kind, start, end, rows) if rows else None


def send_due() -> str:
    """Email every statement that is due and not yet sent."""
    kinds = [k for k in KINDS if enabled(k)]
    if not kinds:
        return "switched off"
    if not email_ready():
        return "waiting for the email (SMTP) settings"
    sent, problem = 0, ""
    try:
        with get_manager_service() as svc:
            now = datetime.fromtimestamp(svc.server_time(), dt_tz.utc)
            if now.hour < safe_int(Setting.get("statement_hour"), 1, 0):
                return "waiting for the sending hour"
            for kind in kinds:
                start, end = period(kind, now.date())
                since = Setting.get(f"statement_{kind}_since")
                if since and end < date.fromisoformat(since):
                    continue          # finished before this report was switched on
                done = StatementLog.objects.filter(kind=kind, start=start).values_list("client_id", flat=True)
                due = list(Client.objects.filter(**{f"statement_{kind}": True}, user__is_active=True, accounts__kind="live", accounts__status="active")
                           .exclude(user__email="").exclude(pk__in=done)
                           .exclude(imported_from_mt5=True, terms_accepted_at__isnull=True)      # brought in from MT5 and not yet welcomed: no statements yet
                           .select_related("user").distinct()[:MAX_PER_RUN - sent])
                if not due:
                    continue
                data = collect(svc, _accounts(due, svc.backend), start, end)
                for client in due:
                    rows = data.get(client.pk)
                    if not rows:
                        continue
                    if kind == "daily" and not any(r["active"] or r["open"] for r in rows):
                        StatementLog.objects.create(client=client, kind=kind, start=start, sent=False)     # a quiet day
                        continue
                    try:
                        deliver(client.user.email, *render(client, kind, start, end, rows))
                    except Exception as exc:        # the mail server: stop and try again on the next run
                        problem = f"email not sent: {type(exc).__name__}"
                        log("statement_failed", client=client, detail=f"{kind} {start}: {exc}"[:250])
                        break
                    StatementLog.objects.create(client=client, kind=kind, start=start)
                    sent += 1
                if problem or sent >= MAX_PER_RUN:
                    break
    except ManagerServiceError as exc:
        problem = str(exc)
    return f"{sent} sent" + (f", {problem}" if problem else "")
