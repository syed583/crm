"""Staff tools to match the CRM against the MT5 server: look up a login, list a group, reconcile everything."""

from core.parsing import safe_int
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from mt5.manager_service import ManagerServiceError, using_fake_backend
from mt5.models import ImportRun, MT5Group

from core.decorators import money_role_required as staff_required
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
    from core.parsing import safe_int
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
    return redirect(request.POST.get("next") or "staff_mt5_check")
