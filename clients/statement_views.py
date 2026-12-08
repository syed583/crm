from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from core.decorators import role_required
from core.models import Setting
from core.parsing import safe_int
from mt5.manager_service import ManagerServiceError

from . import statements
from .models import Client, StatementLog, log


@role_required("Owner")
def statement_settings(request):
    clients = Client.objects.filter(accounts__kind="live").select_related("user").distinct().order_by("user__first_name")
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "save":
            for kind in statements.KINDS:
                statements.switch(kind, request.POST.get(kind) == "on")
            Setting.set("statement_hour", str(min(safe_int(request.POST.get("hour"), 1, 0), 23)))
            log("settings_changed", actor=request.user, request=request, detail="email statements")
            messages.success(request, "Saved. Statements start with the next period that finishes.")
        elif action in ("preview", "test"):
            client = get_object_or_404(Client, pk=safe_int(request.POST.get("client"), 0))
            kind = request.POST.get("kind") if request.POST.get("kind") in statements.KINDS else "daily"
            try:
                made = statements.build_one(client, kind)
            except ManagerServiceError as exc:
                messages.error(request, f"MT5 could not be read: {exc}")
            else:
                if made is None:
                    messages.error(request, "This client has no real account to report on.")
                elif action == "preview":
                    log("statement_previewed", actor=request.user, client=client, request=request, detail=kind)
                    return HttpResponse(made[2])
                elif not statements.email_ready():
                    messages.error(request, "Email is not set up yet, so nothing was sent.")
                elif not request.user.email:
                    messages.error(request, "Your staff login has no email address. Add one first.")
                else:
                    try:
                        statements.deliver(request.user.email, *made)      # to you, never to the client
                        messages.success(request, f"Sample sent to {request.user.email}.")
                    except Exception as exc:
                        messages.error(request, f"The mail server refused it: {type(exc).__name__}: {exc}")
        return redirect("statement_settings")
    return render(request, "staff/statements.html", {
        "kinds": [(k, statements.enabled(k)) for k in statements.KINDS], "hour": Setting.get("statement_hour") or "1",
        "email_ready": statements.email_ready(), "clients": clients, "recent": StatementLog.objects.filter(sent=True).select_related("client__user")[:20]})
