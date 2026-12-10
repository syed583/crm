"""Staff tools to match the CRM against the MT5 server: look up a login, list a group, reconcile everything."""

from core.parsing import safe_next
from core.parsing import safe_int
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from mt5.manager_service import ManagerServiceError, using_fake_backend
from mt5.models import ImportRun, MT5Group

from core.decorators import money_role_required as staff_required, role_required
from .models import Client
from .mt5info import server_address, server_name
from .services import AccountRuleError, attach_existing_login, check_login, group_logins, reconcile_all


def _connection_context():
    from mt5_probe.config import ENV_LOGIN, ENV_SERVER
    import os
    server = os.environ.get(ENV_SERVER, "")
    login = os.environ.get(ENV_LOGIN, "")
    return {
        "conn_server_name": server_name(), "conn_server_address": server_address() or server,
        "conn_manager_login": login, "fake_backend": using_fake_backend(),
        "last_sync": ImportRun.objects.filter(ok=True, source="live").first(),
    }


@staff_required
def mt5_check(request):
    ctx = _connection_context()
    login_raw = (request.GET.get("login") or "").strip()
    group_name = (request.GET.get("group") or "").strip()
    ctx.update({"login_raw": login_raw, "group_name": group_name, "groups": MT5Group.objects.filter(present_in_last_import=True),
                "clients": Client.objects.select_related("user").order_by("user__first_name", "user__last_name")[:500]})
    if login_raw:
        if login_raw.isdigit():
            ctx["check"] = check_login(int(login_raw))
        else:
            messages.error(request, "A login is a number.")
    if group_name:
        ctx["group_result"] = group_logins(group_name)
    return render(request, "staff/mt5_check.html", ctx)


@staff_required
def mt5_reconcile(request):
    ctx = _connection_context()
    ctx["result"] = reconcile_all()
    return render(request, "staff/mt5_reconcile.html", ctx)


@staff_required
@require_POST
def mt5_attach(request):
    login = safe_int(request.POST.get("login"), 0, 0)
    client = get_object_or_404(Client, pk=safe_int(request.POST.get("client_id"), 0))
    try:
        from mt5.manager_service import get_manager_service
        with get_manager_service() as svc:
            info = svc.user_info(login)
        if info is None:
            raise AccountRuleError(f"MT5 has no account {login}.")
        account = attach_existing_login(client, info, actor=request.user, request=request)
        messages.success(request, f"Login {account.login} attached to {client}.")
    except (AccountRuleError, ManagerServiceError) as exc:
        messages.error(request, str(exc))
    return redirect(safe_next(request, "staff_mt5_check"))


@role_required("Owner")
def mt5_import(request):
    """Bring the people already on the MT5 server into the CRM (matched by email), then invite them to choose a password."""
    import csv
    from django.http import HttpResponse
    from core.parsing import spreadsheet_row
    from . import mt5_import as imp
    if request.method == "POST":
        action = request.POST.get("action")
        if request.POST.get("confirm") != "on":
            messages.error(request, "Tick the box to confirm. Nothing was done.")
        elif action == "import":
            try:
                r = imp.apply_plan(request.user, request=request)
            except ManagerServiceError as exc:
                messages.error(request, f"Could not read the MT5 server: {exc}. Nothing was done.")
            else:
                messages.success(request, f"Imported: {r['created']} new client(s), {r['matched']} existing client(s) matched, {r['attached']} MT5 account(s) linked. No email was sent yet.")
                for line in r["errors"]:
                    messages.warning(request, line)
        elif action == "invite":
            try:
                r = imp.send_invitations(request.user, request.build_absolute_uri("/"), limit=safe_int(request.POST.get("limit"), imp.INVITE_BATCH, 1), request=request)
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"{r['sent']} invitation(s) sent, {r['failed']} failed, {r['left']} still waiting.")
                for line in r["errors"]:
                    messages.warning(request, line)
        return redirect("staff_mt5_import")
    plan, error = None, ""
    try:
        plan = imp.build_plan()
    except ManagerServiceError as exc:
        error = str(exc)
    if plan is not None and request.GET.get("csv") == "1":
        out = HttpResponse(content_type="text/csv")
        out["Content-Disposition"] = 'attachment; filename="mt5-import-plan.csv"'
        w = csv.writer(out)
        w.writerow(["email", "name", "country", "action", "existing client", "mt5 logins"])
        for r in plan.rows:
            w.writerow(spreadsheet_row([r.email, r.name, r.country, r.action, str(r.client) if r.client else "", " ".join(str(u.login) for u in r.logins)]))
        return out
    waiting = imp.waiting_invitations()
    return render(request, "staff/mt5_import.html", {
        "plan": plan, "error": error, "preview": plan.rows[:100] if plan else [], "waiting": len(waiting), "email_ready": imp.email_ready(),
        "batch": imp.INVITE_BATCH, "days": imp.INVITE_DAYS, "invited": Client.objects.filter(imported_from_mt5=True, invited_at__isnull=False).count()})
