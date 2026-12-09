"""The team's daily and weekly report: registrations, conversions, money, trading volume and partner performance."""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.mail import EmailMultiAlternatives
from django.db.models import Count, Min, Sum
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from core.parsing import spreadsheet_row
from clients.models import AuditLog, Client, TradingAccount, Transaction, log
from clients.statements import email_ready
from core.decorators import role_required
from core.models import ROLE_FINANCE, ROLE_OWNER, ROLE_SALES, Setting
from ib.models import IBCommission, IBProfile
from mt5.instruments import rebate_lots, standard_sizes
from mt5.manager_service import ManagerServiceError, get_manager_service
from support.models import Ticket


def build(start: date, end: date, *, with_volume: bool = True) -> dict:
    """Figures for the days start to end inclusive. Money is completed client deposits and withdrawals on real accounts."""
    frm = timezone.make_aware(datetime.combine(start, datetime.min.time()))
    to = timezone.make_aware(datetime.combine(end, datetime.max.time()))
    everyone = Client.objects.filter(created_at__range=(frm, to))
    registered = everyone.exclude(imported_from_mt5=True)           # people brought in from MT5 did not register in this period
    money = Transaction.objects.filter(status="completed", reviewed_at__range=(frm, to)).exclude(account__kind="demo").exclude(method="internal")
    deposits, withdrawals = money.filter(type="deposit"), money.filter(type="withdrawal")
    first = (Transaction.objects.filter(type="deposit", status="completed").exclude(account__kind="demo").exclude(method="internal")
             .values("client").annotate(at=Min("reviewed_at")).filter(at__range=(frm, to)))
    ftd = [row["client"] for row in first]
    dep, wd = deposits.aggregate(s=Sum("amount"))["s"] or Decimal("0"), withdrawals.aggregate(s=Sum("amount"))["s"] or Decimal("0")
    out = {
        "start": start, "end": end,
        "registrations": registered.count(),
        "kyc_approved": AuditLog.objects.filter(action="kyc_approved", at__range=(frm, to)).count(),
        "new_accounts": TradingAccount.objects.filter(created_at__range=(frm, to), kind="live", attached_existing=False).count(),
        "imported": everyone.filter(imported_from_mt5=True).count(),
        "first_deposits": len(ftd),
        "conversion": round(100.0 * Client.objects.filter(pk__in=ftd, created_at__range=(frm, to)).count() / registered.count(), 1) if registered else 0.0,
        "deposits": dep, "deposit_count": deposits.count(), "withdrawals": wd, "withdrawal_count": withdrawals.count(), "net": dep - wd,
        "pending": Transaction.objects.filter(status="pending").count(),
        "tickets": Ticket.objects.filter(created_at__range=(frm, to)).count(),
        "complaints": Ticket.objects.filter(created_at__range=(frm, to), category="complaint").count(),
        "lots": None, "traders": None, "volume_error": "", "ibs": [],
    }
    earned = {r["ib"]: r for r in IBCommission.objects.filter(earned_at__range=(frm, to)).values("ib").annotate(amount=Sum("amount"), lots=Sum("lots"))}
    joined = {r["referred_by"]: r["n"] for r in registered.exclude(referred_by=None).values("referred_by").annotate(n=Count("id"))}
    for ib in IBProfile.objects.filter(pk__in=set(earned) | set(joined)).select_related("client__user"):
        e = earned.get(ib.pk, {})
        out["ibs"].append({"code": ib.code, "name": str(ib.client), "new_clients": joined.get(ib.pk, 0), "lots": e.get("lots") or Decimal("0"),
                           "commission": e.get("amount") or Decimal("0")})
    out["ibs"].sort(key=lambda r: (-r["commission"], -r["new_clients"]))
    if with_volume:
        try:
            with get_manager_service() as svc:
                contracts = svc.contract_sizes()
                standard = standard_sizes(contracts)
                users = {u.login: u.group for u in svc.users_in_group("*")}
                deals = svc.deals_in_group("*", calendar.timegm(start.timetuple()), calendar.timegm(end.timetuple()) + 86399)
            real = [d for d in deals if d.action in (0, 1) and not users.get(d.login, "demo").lower().startswith(("demo", "coverage"))]
            out["lots"] = round(sum(rebate_lots(d.symbol, d.volume_lots, contracts.get(d.symbol), standard) for d in real), 2)
            out["traders"] = len({d.login for d in real})
        except ManagerServiceError as exc:
            out["volume_error"] = str(exc)
    return out


def lines(r: dict) -> list[tuple[str, str]]:
    return [("New registrations", str(r["registrations"])), ("Identity approved", str(r["kyc_approved"])), ("New live accounts", str(r["new_accounts"])),
            ("First-time depositors", str(r["first_deposits"])), ("Registered and funded in the period", f"{r['conversion']}%"),
            ("Deposits", f"{r['deposits']:,.2f} ({r['deposit_count']})"), ("Withdrawals", f"{r['withdrawals']:,.2f} ({r['withdrawal_count']})"),
            ("Net money in", f"{r['net']:,.2f}"), ("Waiting for approval now", str(r["pending"])),
            ("Lots traded (real)", "not read" if r["lots"] is None else f"{r['lots']:,.2f} by {r['traders']} accounts"),
            ("Support tickets", f"{r['tickets']} ({r['complaints']} complaints)")] + (
        [("Brought in from MT5 (not counted above)", str(r["imported"]))] if r.get("imported") else [])


def label(r: dict) -> str:
    return f"{r['start']:%d %b %Y}" if r["start"] == r["end"] else f"{r['start']:%d %b} to {r['end']:%d %b %Y}"


def text_of(r: dict) -> str:
    body = "\n".join(f"{name}: {value}" for name, value in lines(r))
    ibs = "\n".join(f"  {i['code']} {i['name']}: {i['new_clients']} new, {i['lots']} lots, {i['commission']} commission" for i in r["ibs"][:10])
    return f"{Setting.get('company_name')} report, {label(r)}\n\n{body}\n\nPartners:\n{ibs or '  none active'}"


def recipients() -> list[str]:
    return [e.strip() for e in Setting.get("team_report_emails").split(",") if "@" in e]


def due(today: date) -> list[tuple[str, date, date]]:
    out = []
    if Setting.get("team_report_daily") == "1":
        out.append(("daily", today - timedelta(days=1), today - timedelta(days=1)))
    if Setting.get("team_report_weekly") == "1":
        monday = today - timedelta(days=today.weekday() + 7)
        out.append(("weekly", monday, monday + timedelta(days=6)))
    return [(k, a, b) for k, a, b in out if Setting.get(f"team_report_{k}_sent") != a.isoformat()]


def send_due(today: date | None = None) -> str:
    """Email the finished day's or week's report once, and tell connected staff on Telegram."""
    today = today or timezone.localdate()
    todo = due(today)
    if not todo:
        return "nothing due"
    from core import telegram
    sent = 0
    for kind, start, end in todo:
        report = build(start, end)
        text = text_of(report)
        if recipients():
            if not email_ready():
                return "waiting for the email (SMTP) settings"
            try:
                message = EmailMultiAlternatives(f"{Setting.get('company_name')}: {kind} report, {label(report)}", text, None, recipients())
                message.attach_alternative(render_html(report), "text/html")
                message.send()
            except Exception as exc:
                log("team_report_failed", detail=f"{kind}: {exc}"[:250])
                return f"email not sent: {type(exc).__name__}"
        telegram.tell_staff(text, roles=("Owner",))
        Setting.set(f"team_report_{kind}_sent", start.isoformat())
        sent += 1
    return f"{sent} sent"


def render_html(r: dict) -> str:
    from django.template.loader import render_to_string
    return render_to_string("email/team_report.html", {"r": r, "lines": lines(r), "period": label(r), "company": Setting.get("company_name")})


@role_required(ROLE_OWNER, ROLE_FINANCE, ROLE_SALES)
def team_report(request):
    if request.method == "POST":
        if request.user.is_superuser or request.user.groups.filter(name=ROLE_OWNER).exists():
            Setting.set("team_report_emails", request.POST.get("emails", "").strip()[:500])
            for kind in ("daily", "weekly"):
                Setting.set(f"team_report_{kind}", "1" if request.POST.get(kind) == "on" else "0")
            log("settings_changed", actor=request.user, request=request, detail="team report")
            messages.success(request, "Saved.")
        else:
            messages.error(request, "Only the Owner can change who gets the report.")
        return redirect("team_report")
    today = timezone.localdate()
    choices = {"yesterday": (today - timedelta(days=1), today - timedelta(days=1)), "today": (today, today),
               "week": (today - timedelta(days=6), today), "month": (today - timedelta(days=29), today)}
    key = request.GET.get("period") if request.GET.get("period") in choices else "week"
    report = build(*choices[key])
    if request.GET.get("csv") == "1":
        import csv
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="report-{report["start"]}-{report["end"]}.csv"'
        w = csv.writer(response)
        w.writerows(lines(report))
        w.writerow([])
        w.writerow(["partner", "name", "new clients", "lots", "commission"])
        for i in report["ibs"]:
            w.writerow(spreadsheet_row([i["code"], i["name"], i["new_clients"], i["lots"], i["commission"]]))
        return response
    return render(request, "portal/team_report.html", {
        "r": report, "lines": lines(report), "period": label(report), "key": key, "emails": Setting.get("team_report_emails"),
        "daily": Setting.get("team_report_daily") == "1", "weekly": Setting.get("team_report_weekly") == "1", "email_ready": email_ready()})
