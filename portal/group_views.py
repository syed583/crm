"""Owner pages: MT5 groups (create, edit, remove) and moving an account between groups."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render

from clients.models import TradingAccount
from core.decorators import role_required
from core.parsing import safe_int
from mt5.admin_service import MANAGEABLE_PREFIXES, CONNECT_FLAG, get_admin_service, manageable
from mt5.group_admin import GroupRuleError, accounts_on_server, create_group, edit_group, kind_of, move_account, remove_group
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group

ERRORS = (GroupRuleError, ManagerServiceError)


def _rows(q="", kind=""):
    qs = MT5Group.objects.filter(present_in_last_import=True).select_related("mapping").order_by("name")
    if q:
        qs = qs.filter(name__icontains=q)
    rows = []
    for g in qs:
        if not manageable(g.name) or (kind and kind_of(g.name) != kind):
            continue
        g.can_login = g.permissions_flags is None or bool(g.permissions_flags & CONNECT_FLAG)
        g.demo = kind_of(g.name) == "demo"
        rows.append(g)
    return rows


@role_required("Owner")
def group_list(request):
    if request.method == "POST":
        try:
            group = create_group(request.POST.get("name", ""), request.POST.get("template", ""), actor=request.user, request=request)
        except ERRORS as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Group {group.name} created on MT5. Set its product and 'open for new accounts' on Group mapping.")
            return redirect("mt5_group_edit", pk=group.pk)
    q, kind = request.GET.get("q", "").strip(), request.GET.get("kind", "")
    rows = _rows(q, kind)
    return render(request, "portal/mt5_groups.html", {
        "rows": rows[:300], "total": len(rows), "q": q, "kind": kind, "templates": _rows(), "prefixes": MANAGEABLE_PREFIXES,
        "posted_name": request.POST.get("name", ""),
    })


@role_required("Owner")
def group_edit(request, pk):
    group = get_object_or_404(MT5Group, pk=pk, present_in_last_import=True)
    if not manageable(group.name):
        messages.error(request, "This group cannot be changed from the CRM.")
        return redirect("mt5_groups")
    if request.method == "POST":
        try:
            if request.POST.get("action") == "remove":
                remove_group(group, typed_name=request.POST.get("typed_name", ""), actor=request.user, request=request)
                messages.success(request, f"Group {group.name} removed from MT5.")
                return redirect("mt5_groups")
            if request.POST.get("confirm") != "on":
                raise GroupRuleError("Tick the box to confirm the change on the live server.")
            try:
                margin_call, stop_out = float(request.POST.get("margin_call", "")), float(request.POST.get("stop_out", ""))
            except ValueError:
                raise GroupRuleError("Margin call and stop out must be numbers.")
            edit_group(group, connection=request.POST.get("connection") == "on", margin_call=margin_call, stop_out=stop_out,
                       actor=request.user, request=request)
        except ERRORS as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"{group.name} saved on MT5.")
        return redirect("mt5_group_edit", pk=pk)
    config, count, error = None, None, ""
    try:
        with get_admin_service() as adm:
            config = adm.group(group.name)
        count = accounts_on_server(group.name)
    except ManagerServiceError as exc:
        error = str(exc)
    return render(request, "portal/mt5_group_edit.html", {
        "group": group, "config": config, "count": count, "error": error, "mapping": GroupMapping.objects.filter(group=group).first(),
    })


@role_required("Owner")
def account_move(request, login):
    account = TradingAccount.objects.select_related("client__user", "group").filter(login=login).first()
    if request.method == "POST":
        target = get_object_or_404(MT5Group, pk=safe_int(request.POST.get("group"), 0), present_in_last_import=True)
        if request.POST.get("confirm") != "on":
            messages.error(request, "Tick the box to confirm the move on the live server.")
        else:
            try:
                old = move_account(login, target, actor=request.user, request=request)
            except ERRORS as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"Login {login} moved from {old} to {target.name}.")
                if account:
                    return redirect("staff_client_detail", pk=account.client_id)
                return redirect("staff_mt5_users")
        return redirect("mt5_account_move", login=login)
    info, trades, error, targets = None, (0, 0), "", []
    try:
        with get_manager_service() as svc:
            info = svc.user_info(login)
            if info:
                trades = svc.open_trade_counts(login)
    except ManagerServiceError as exc:
        error = str(exc)
    if info:
        current = MT5Group.objects.filter(name=info.group).first()
        currency = current.currency if current else "USD"
        books = {m.group_id: m.get_book_display() for m in GroupMapping.objects.exclude(book="")}
        for g in _rows(kind=kind_of(info.group)):
            if g.name != info.group and g.can_login and (g.currency or "USD") == (currency or "USD"):
                g.book_label = books.get(g.pk, "book not set")
                targets.append(g)
    return render(request, "portal/mt5_move.html", {
        "login": login, "info": info, "account": account, "positions": trades[0], "orders": trades[1], "error": error,
        "targets": targets, "movable": bool(info) and manageable(info.group) and not any(trades),
    })
