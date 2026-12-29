"""Staff pages: client list, client detail with KYC review and account opening, KYC queue, document download."""

from core.parsing import safe_next
from core.parsing import safe_int
from datetime import datetime, timezone as dt_timezone

from django.utils import timezone

from django.contrib import messages
from django.db.models import OuterRef, Q, Subquery
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from mt5.manager_service import ManagerServiceError, using_fake_backend

from .decorators import staff_required
from core.decorators import money_role_required
from .forms import ClientFilterForm, DocumentReviewForm, KYCReviewForm, OpenAccountForm
from .models import AuditLog, Client, DemoMark, KYCDocument, TradingAccount, log
from .services import AccountRuleError, open_account, refresh_account, reset_password, review_kyc

from django.core.exceptions import PermissionDenied

from core.access import allowed, is_blocked, permissions_of, refusal
from . import onboarding, summary_check
from .symbols import symbols_of, symbol_sets

STAFF_ONE_TIME_KEY = "staff_one_time_credentials"
from core.crypto import from_session, sealed_for_session  # noqa: E402


CLIENT_PAGE_SIZES = (15, 25, 50, 100)
CLIENT_SORTS = {"name": ("user__first_name", "user__last_name"), "country": ("country",), "status": ("kyc_status",), "registered": ("created_at",)}


def _can_money(user) -> bool:
    """Who gets the quick Deposit and Withdraw buttons: the same people who may post money at all (Owner or Finance, with full access to the money area)."""
    from core.access import level
    from core.models import MONEY_ROLES, has_role
    return has_role(user, *MONEY_ROLES) and level(user, "money") == "full"


@staff_required
def client_list(request):
    from django.core.paginator import Paginator
    from core.ipcountry import code_of_country, flag
    form = ClientFilterForm(request.GET or None)
    qs = Client.objects.select_related("user", "owner", "referred_by__client__user", "referred_by__plan",
                                       "referred_by__parent__client__user").prefetch_related("accounts")
    logins = AuditLog.objects.filter(client=OuterRef("pk"), action="client_login").order_by("-at")
    qs = qs.annotate(last_login_at=Subquery(logins.values("at")[:1]), last_ip=Subquery(logins.values("ip")[:1]))
    if form.is_valid():
        cd = form.cleaned_data
        q = cd.get("q")
        if q:
            cond = (Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q) |
                    Q(user__email__icontains=q) | Q(user__username__icontains=q))
            digits = "".join(ch for ch in q if ch.isdigit())
            if q.isdigit():
                cond |= Q(accounts__login=int(q))
            number = q.lstrip("#")
            if number.isdigit() and len(number) <= 18:        # the client ID (shown as "ID 42" on the list and the client page)
                cond |= Q(pk=int(number))
            if len(digits) >= 5:
                cond |= Q(phone__contains=digits)
            qs = qs.filter(cond).distinct()
        if cd.get("kyc"):
            qs = qs.filter(kyc_status=cd["kyc"])
        if cd.get("kind"):
            qs = qs.filter(entity_type=cd["kind"])
        if cd.get("owner"):
            qs = qs.filter(owner_id=safe_int(cd["owner"], 0))
        if cd.get("date_from"):
            qs = qs.filter(created_at__date__gte=cd["date_from"])
        if cd.get("date_to"):
            qs = qs.filter(created_at__date__lte=cd["date_to"])
    sort = request.GET.get("sort") if request.GET.get("sort") in CLIENT_SORTS else "registered"
    descending = request.GET.get("dir", "desc" if sort == "registered" else "asc") == "desc"
    qs = qs.order_by(*[("-" if descending else "") + f for f in CLIENT_SORTS[sort]], "-pk")
    if request.GET.get("export") == "1":
        from core.models import ROLE_ADMIN, ROLE_OWNER, has_role
        if not has_role(request.user, ROLE_OWNER, ROLE_ADMIN):       # the whole client list with contact details leaves the CRM: Owner and Admin only
            messages.error(request, "Only the Owner and Admin roles can download the client list.")
            return redirect("staff_clients")
        return _export_clients(request, qs)
    per = safe_int(request.GET.get("per"), 15)
    per = per if per in CLIENT_PAGE_SIZES else 15
    page = Paginator(qs, per).get_page(request.GET.get("page"))
    for c in page.object_list:
        live = sorted(a.login for a in c.accounts.all() if a.kind == "live")
        c.live_logins, c.more_logins = live[:1], max(0, len(live) - 1)
        c.flag = flag(code_of_country(c.country))
        ib = c.referred_by
        c.ib_line, c.ib_upper = None, None
        if ib is not None:
            c.ib_line = (ib.depth, ib.client.full_name or ib.code, ib)
            if ib.parent_id:
                up = ib.parent
                c.ib_upper = (max(1, ib.depth - 1), up.client.full_name or up.code)
    nums = sorted({1, 2, page.paginator.num_pages, page.number - 1, page.number, page.number + 1} & set(range(1, page.paginator.num_pages + 1)))
    pages = []
    for n in nums:
        if pages and n - pages[-1] > 1:
            pages.append(None)
        pages.append(n)
    keep = request.GET.copy()
    keep.pop("page", None)
    keep_sort = request.GET.copy()
    for k in ("page", "sort", "dir"):
        keep_sort.pop(k, None)
    return render(request, "staff/clients.html", {
        "form": form, "page": page, "pages": pages, "total": page.paginator.count, "per": per, "sizes": CLIENT_PAGE_SIZES,
        "sort": sort, "descending": descending, "query": keep.urlencode(), "query_sort": keep_sort.urlencode(), "can_money": _can_money(request.user),
        "filtered": any(request.GET.get(k) for k in ("q", "kyc", "kind", "owner", "date_from", "date_to")),
        "pending": Client.objects.filter(kyc_status=Client.KYC.PENDING).count(),
    })


def _export_clients(request, qs):
    """The filtered list as a spreadsheet file. Who downloaded it is written to the audit log."""
    import csv
    from django.http import HttpResponse
    from core.ipcountry import country_name, code_of_country
    log("clients_exported", actor=request.user, request=request, detail=f"Client list downloaded: {qs.count()} row(s)")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="clients-{timezone.now():%Y%m%d-%H%M}.csv"'
    from core.parsing import spreadsheet_row
    w = csv.writer(response)
    w.writerow(["Client ID", "Name", "Email", "Phone", "Country", "Status", "Type", "MT5 logins (live)", "IB", "IB code", "Rebate rule", "Sales", "Registered (UTC)"])
    for c in qs.iterator(chunk_size=500):
        live = sorted(a.login for a in c.accounts.all() if a.kind == "live")
        ib = c.referred_by
        w.writerow(spreadsheet_row([c.pk, c.full_name, c.email, c.phone, c.country, c.get_kyc_status_display(), c.get_entity_type_display(), " ".join(map(str, live)),
                                    (ib.client.full_name if ib else ""), (ib.code if ib else ""), (ib.plan.name if ib and ib.plan_id else ""),
                                    (c.owner.get_full_name() or c.owner.username) if c.owner_id else "", c.created_at.astimezone(dt_timezone.utc).strftime("%Y-%m-%d %H:%M")]))
    return response


@staff_required
def staff_search(request):
    """One box for staff: a client by name, email, phone, user ID or client ID, an MT5 login, or a lead. An exact login goes straight
    to that account. A number such as 42 or #42 also finds the client whose client ID or user ID is 42."""
    from core.access import level
    q = (request.GET.get("q") or "").strip()[:80]
    out = {"q": q, "clients": [], "accounts": [], "leads": []}
    if len(q) >= 2 or q.isdigit():
        digits = "".join(ch for ch in q if ch.isdigit())
        if q.isdigit() and len(q) <= 18:
            exact = TradingAccount.objects.filter(login=int(q)).first()
            if exact is not None:
                return redirect("staff_account_detail", pk=exact.pk)
            out["accounts"] = list(TradingAccount.objects.filter(login__startswith=q).select_related("client__user")[:15])
        cond = Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q) | Q(user__email__icontains=q) | Q(user__username__icontains=q)
        if len(digits) >= 5:
            cond |= Q(phone__contains=digits)
        number = q.lstrip("#")
        if number.isdigit() and len(number) <= 18:       # a client ID or user ID (a longer number cannot be one)
            cond |= Q(pk=int(number)) | Q(user_id=int(number))
        out["clients"] = list(Client.objects.filter(cond).select_related("user").distinct()[:15])
        if level(request.user, "sales") != "none":
            from sales.models import Lead
            lead_cond = Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(email__icontains=q)
            if len(digits) >= 5:
                lead_cond |= Q(phone__contains=digits)
            out["leads"] = list(Lead.objects.filter(lead_cond)[:15])
    out["nothing"] = len(q) >= 2 and not (out["clients"] or out["accounts"] or out["leads"])
    return render(request, "staff/search.html", {**out, "nav_query": q, "can_money": _can_money(request.user)})


@staff_required
def kyc_queue(request):
    from . import kyc_sumsub
    clients = Client.objects.filter(kyc_status=Client.KYC.PENDING).select_related("user").order_by("kyc_submitted_at")
    red = Client.objects.filter(sumsub_answer="RED").exclude(kyc_status=Client.KYC.APPROVED).select_related("user").order_by("-sumsub_checked_at")[:100]
    return render(request, "staff/kyc_queue.html", {"clients": clients, "red": [(c, kyc_sumsub.explain(c.sumsub_note, c.sumsub_reject_type)) for c in red]})


def _client_stats(client):
    from django.db.models import Sum
    accounts = list(client.accounts.all())
    live = [a for a in accounts if a.kind == "live"]
    done = client.transactions.filter(status="completed").exclude(account__kind="demo")
    return {
        "live": len(live), "demo": len(accounts) - len(live),
        "balance": sum((a.last_balance or 0) for a in live), "equity": sum((a.last_equity or 0) for a in live),
        "credit": sum((a.last_credit or 0) for a in live),
        "deposits": done.filter(type="deposit").aggregate(s=Sum("amount"))["s"] or 0,
        "withdrawals": done.filter(type="withdrawal").aggregate(s=Sum("amount"))["s"] or 0,
        "pending_tx": client.transactions.filter(status="pending").count(),
        "open_tasks": client.tasks.filter(done=False).count(),
    }


def _managers():
    """Team members a client can be given to as account manager."""
    from django.contrib.auth import get_user_model
    from core.models import ROLES
    return list(get_user_model().objects.filter(is_staff=True, is_active=True, groups__name__in=ROLES).distinct().order_by("first_name", "username"))


def _ib_chain(client):
    """The IBs above this client now, nearest first, for the client's page."""
    ib = client.referred_by
    return ib.chain_up() if ib else []


def _active_ibs():
    from ib.models import IBProfile
    return IBProfile.objects.filter(status="active").select_related("client__user").order_by("code")


@staff_required
def client_detail(request, pk):
    client = get_object_or_404(Client.objects.select_related("user"), pk=pk)
    pay = request.GET.get("pay") if request.GET.get("pay") in ("deposit", "withdrawal") else ""      # the quick Deposit / Withdraw buttons preselect the type
    review_form = KYCReviewForm(prefix="kyc")
    live_form = OpenAccountForm(kind=TradingAccount.Kind.LIVE, prefix="live", staff=True)       # staff choose from every group
    demo_form = OpenAccountForm(kind=TradingAccount.Kind.DEMO, prefix="demo", staff=True)

    if request.method == "POST":
        action = request.POST.get("action")
        needs = {"review_kyc": "kyc", "kyc_override": "kyc", "review_document": "kyc", "scan_document": "kyc", "open_live": "open_account",
                 "open_demo": "open_account", "reset_password": "password"}.get(action)
        if needs and not allowed(request.user, needs):
            messages.error(request, refusal(needs))
            return redirect("staff_client_detail", pk=pk)
        if action == "set_manager":
            from core.models import has_role
            if not has_role(request.user, "Owner", "Admin"):
                messages.error(request, "Only a Super admin or an Admin can change a client's account manager.")
                return redirect("staff_client_detail", pk=pk)
            manager = next((u for u in _managers() if str(u.pk) == request.POST.get("manager")), None)
            if request.POST.get("manager") and manager is None:
                messages.error(request, "Choose a team member.")
                return redirect("staff_client_detail", pk=pk)
            before = client.owner
            client.owner = manager
            client.save(update_fields=["owner"])
            log("client_manager_changed", actor=request.user, client=client, request=request,
                detail=f"{before or 'nobody'} -> {manager or 'nobody'}")
            messages.success(request, f"Account manager: {manager.get_full_name() or manager.username}." if manager else "Account manager removed.")
            return redirect("staff_client_detail", pk=pk)
        if action == "assign_ib":
            from core.models import MONEY_ROLES, has_role
            from ib.models import IBProfile
            from ib.services import assign_client
            from ib.views import _when_from
            try:
                if not has_role(request.user, *MONEY_ROLES):
                    raise AccountRuleError("Only the Owner and Finance can move a client to another IB.")
                ib = get_object_or_404(IBProfile, pk=safe_int(request.POST.get("ib"), 0))
                row = assign_client(client, ib, actor=request.user, effective_from=_when_from(request.POST.get("effective")), source="staff", request=request)
                from ib.services import placed_message
                messages.success(request, f"Now under IB {ib.code}. Trades before that moment keep their earlier IB. " + placed_message(row.placed))
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            return redirect("staff_client_detail", pk=pk)
        if action == "review_kyc":
            review_form = KYCReviewForm(request.POST, prefix="kyc")
            if review_form.is_valid():
                approve = review_form.cleaned_data["decision"] == "approve"
                if approve:
                    from . import kyc_sumsub
                    if kyc_sumsub.person_flow(client):
                        messages.error(request, "KYC is decided by Sumsub automatically. Staff cannot approve a client.")
                        return redirect("staff_client_detail", pk=pk)
                    lacking = onboarding.missing(client)
                    if lacking:
                        messages.error(request, "Not approved yet. Still needed: " + ", ".join(lacking) + ".")
                        return redirect("staff_client_detail", pk=pk)
                    if client.onboarded_by_id == request.user.pk and not request.user.is_superuser:
                        messages.error(request, "You made this application, so a colleague must approve it.")
                        return redirect("staff_client_detail", pk=pk)
                try:
                    review_kyc(client, approve=approve, reviewer=request.user,
                               reason=review_form.cleaned_data.get("reason", ""), request=request)
                except AccountRuleError as exc:
                    messages.error(request, str(exc))
                    return redirect("staff_client_detail", pk=pk)
                messages.success(request, "KYC approved." if approve else "KYC rejected.")
                if approve:
                    opened = onboarding.auto_open_account(client, actor=request.user, request=request)
                    if opened:
                        messages.success(request, f"Live account {opened.login} was opened automatically. The client sets its password with Reset password.")
                return redirect("staff_client_detail", pk=pk)
        elif action == "kyc_override":
            # Sumsub said RED and the team, knowing the client, approves anyway: Owner or Compliance, with a written reason (kept in the log with Sumsub's own reason)
            reason = (request.POST.get("override_reason") or "").strip()
            lacking = onboarding.missing(client)
            try:
                if lacking:
                    raise AccountRuleError("Not approved yet. Still needed: " + ", ".join(lacking) + ".")
                if client.onboarded_by_id == request.user.pk and not request.user.is_superuser:
                    raise AccountRuleError("You made this application, so a colleague must approve it.")
                review_kyc(client, approve=True, reviewer=request.user, reason=reason, request=request, override=True)
            except AccountRuleError as exc:
                messages.error(request, str(exc))
                return redirect("staff_client_detail", pk=pk)
            messages.success(request, "KYC approved by staff although Sumsub said RED. The reason is written in the log.")
            opened = onboarding.auto_open_account(client, actor=request.user, request=request)
            if opened:
                messages.success(request, f"Live account {opened.login} was opened automatically. The client sets its password with Reset password.")
            return redirect("staff_client_detail", pk=pk)
        elif action == "review_document":
            doc = get_object_or_404(KYCDocument, pk=safe_int(request.POST.get("doc_id"), 0), client=client)
            f = DocumentReviewForm(request.POST)
            if f.is_valid():
                doc.status = f.cleaned_data["status"]
                doc.review_note = f.cleaned_data["review_note"]
                doc.save(update_fields=["status", "review_note"])
                log("kyc_document_reviewed", actor=request.user, client=client, request=request,
                    detail=f"{doc.get_doc_type_display()}: {doc.status}")
                messages.success(request, "Document updated.")
                return redirect("staff_client_detail", pk=pk)
        elif action == "scan_document":
            from .ocr import scan_document
            doc = get_object_or_404(KYCDocument, pk=safe_int(request.POST.get("doc_id"), 0), client=client)
            found = scan_document(doc)
            log("kyc_document_scanned", actor=request.user, client=client, request=request, detail=doc.get_doc_type_display())
            if not found:
                messages.info(request, "This kind of document is not scanned.")
            elif found.get("error"):
                messages.error(request, found["error"])
            else:
                messages.success(request, "Document scanned.")
            return redirect("staff_client_detail", pk=pk)
        elif action in ("open_live", "open_demo"):
            kind = TradingAccount.Kind.LIVE if action == "open_live" else TradingAccount.Kind.DEMO
            form = OpenAccountForm(request.POST, kind=kind, prefix=kind, staff=True)
            if form.is_valid():
                try:
                    account, created = open_account(client, form.cleaned_data["mapping"], form.cleaned_data["leverage"],
                                                    kind, actor=request.user, request=request, by_staff=True)
                except (AccountRuleError, ManagerServiceError) as exc:
                    messages.error(request, f"Account not opened: {exc}")
                else:
                    request.session[STAFF_ONE_TIME_KEY] = sealed_for_session({"account_id": account.pk, "login": created.login,
                                                           "master": created.master_password,
                                                           "investor": created.investor_password})
                    messages.success(request, f"Account {created.login} opened.")
                    return redirect("staff_client_detail", pk=pk)
            if kind == TradingAccount.Kind.LIVE:
                live_form = form
            else:
                demo_form = form
        elif action == "reset_password":
            account = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client)
            try:
                new = reset_password(account, actor=request.user, request=request,
                                     investor=request.POST.get("which") == "investor")
            except ManagerServiceError as exc:
                messages.error(request, f"Password reset failed: {exc}")
            else:
                request.session[STAFF_ONE_TIME_KEY] = sealed_for_session({"account_id": account.pk, "login": account.login,
                                                       "master": None if request.POST.get("which") == "investor" else new,
                                                       "investor": new if request.POST.get("which") == "investor" else None})
                return redirect("staff_client_detail", pk=pk)
        elif action == "reconcile":
            from .services import compare_account
            results = []
            try:
                from mt5.manager_service import get_manager_service
                with get_manager_service() as svc:
                    for acc in client.accounts.all():
                        info = svc.user_info(acc.login) if acc.backend == svc.backend else None
                        rows = compare_account(acc, info) if info else []
                        core_ok = bool(info) and all(r["same"] for r in rows if r["field"] in ("Login", "Group", "Leverage"))
                        results.append({"login": acc.login, "found": bool(info), "group_mt5": info.group if info else "", "leverage_mt5": info.leverage if info else "",
                                        "balance_mt5": info.balance if info else None, "last_seen": info.last_seen if info else None, "ok": core_ok,
                                        "mismatch": [r["field"] for r in rows if not r["same"] and r["field"] in ("Group", "Leverage", "Name", "Email")]})
                        if info:
                            acc.last_balance, acc.last_equity, acc.last_credit = info.balance, info.equity, info.credit
                            acc.save(update_fields=["last_balance", "last_equity", "last_credit"])
                request.session["reconcile_results"] = [{**r, "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None} for r in results]
                log("client_reconciled", actor=request.user, client=client, request=request, detail=f"{len(results)} account(s)")
            except ManagerServiceError as exc:
                messages.error(request, f"Could not reach MT5: {exc}")
            return redirect("staff_client_detail", pk=pk)
        elif action in ("company_aml_send", "company_aml_refresh"):
            from . import company_aml
            if not allowed(request.user, "kyc"):
                messages.error(request, refusal("kyc"))
            elif client.entity_type != Client.Entity.COMPANY or not hasattr(client, "company"):
                messages.error(request, "This client has no company details to check.")
            elif not company_aml.enabled():
                messages.error(request, "The company background check is off. The Owner switches it on in Settings > Company background check.")
            elif action == "company_aml_send":
                if company_aml.send(client, actor=request.user, request=request):
                    messages.success(request, "Company sent to Sumsub for the background check. The result shows here; it does not decide KYC.")
                else:
                    client.company.refresh_from_db()
                    messages.error(request, client.company.aml_note or "Not sent to Sumsub.")
            else:
                outcome = company_aml.refresh(client, request=request)
                client.company.refresh_from_db()
                if outcome == "error":
                    messages.error(request, client.company.aml_note)
                else:
                    messages.info(request, f"Sumsub background check: {outcome}.")
            return redirect("staff_client_detail", pk=pk)
        elif action in ("sumsub_start", "sumsub_refresh"):
            from . import kyc_sumsub
            if not allowed(request.user, "kyc"):
                messages.error(request, refusal("kyc"))
            elif client.entity_type == Client.Entity.COMPANY:
                messages.error(request, "A company is verified by our team. Use Company background check (Sumsub) for it.")
            elif not kyc_sumsub.enabled():
                messages.error(request, "Sumsub is off. The Owner switches it on in Settings > Sumsub identity check.")
            elif action == "sumsub_start":
                if kyc_sumsub.start(client, actor=request.user, request=request):
                    messages.success(request, "Sent to Sumsub. Its answer will update the KYC status.")
                else:
                    messages.error(request, client.sumsub_note or "Not sent to Sumsub.")
            else:
                outcome = kyc_sumsub.refresh(client, request=request)
                if outcome == "error":
                    messages.error(request, client.sumsub_note)
                else:
                    messages.info(request, f"Sumsub status: {outcome or 'no applicant yet'}.")
            return redirect("staff_client_detail", pk=pk)
        elif action == "refresh":
            account = get_object_or_404(TradingAccount, pk=safe_int(request.POST.get("account_id"), 0), client=client)
            try:
                refresh_account(account)
                messages.success(request, f"Balance for {account.login} refreshed.")
            except ManagerServiceError as exc:
                messages.error(request, f"Could not read the account: {exc}")
            return redirect("staff_client_detail", pk=pk)

    from . import kyc_sumsub
    if request.method == "GET" and kyc_sumsub.needs_refresh(client):     # until the webhook can reach the server, ask Sumsub when the page opens
        kyc_sumsub.refresh(client, request=request)
        client.refresh_from_db()
    from . import company_aml
    company = getattr(client, "company", None) if client.entity_type == Client.Entity.COMPANY else None
    company_box = {"profile": company, "on": company_aml.enabled(), "problem": company_aml.problem(), "switched": company_aml.is_on(),
                   "why": kyc_sumsub.explain(company.aml_note) if company and company.aml_answer == "RED" else None} if company else None
    sumsub_box = {"on": kyc_sumsub.person_flow(client), "problem": kyc_sumsub.problem(), "switched": kyc_sumsub.is_on(),
                  "why": kyc_sumsub.explain(client.sumsub_note, client.sumsub_reject_type) if client.sumsub_answer == "RED" else None,
                  "can_override": kyc_sumsub.person_flow(client) and client.sumsub_answer == "RED" and client.kyc_status != Client.KYC.APPROVED}
    from sales.models import Stage
    Stage.ensure_verified()                     # older pipelines get the 'Verified' stage, so an approved client is not shown as 'KYC pending'
    from core import ipcountry
    from core.models import has_role
    creds = from_session(request.session.pop(STAFF_ONE_TIME_KEY, None))
    if creds:
        log("credentials_shown", actor=request.user, client=client,
            account=TradingAccount.objects.filter(pk=creds.get("account_id")).first(), request=request,
            detail="shown to staff once")
    from sales.forms import ActivityForm, TaskForm
    from sales.models import MessageTemplate, Lead
    from sales.services import timeline
    from core.models import Setting
    company = Setting.get("company_name")
    rendered = []
    for tpl in MessageTemplate.objects.filter(active=True):
        subj, body = tpl.render(client.user, agent=request.user, company=company)
        rendered.append({"t": tpl, "subject": subj, "body": body})
    alert_days = int(Setting.get("kyc_expiry_alert_days") or 30)
    from django.utils import timezone as _tz
    soon = _tz.now().date() + _tz.timedelta(days=alert_days)
    return render(request, "staff/client_detail.html", {
        "client": client,
        "ib_chain": _ib_chain(client), "active_ibs": _active_ibs(),
        "may": permissions_of(request.user),
        "sumsub": sumsub_box, "company_aml": company_box,
        "blocked_country": is_blocked(client.country),
        "timeline": timeline(client=client),
        "activity_form": ActivityForm(initial={"type": "call", "direction": "out"}),
        "task_form": TaskForm(initial={"assigned_to": request.user, "due_at": _tz.now() + _tz.timedelta(days=1)}),
        "tasks": client.tasks.filter(done=False),
        "templates": rendered,
        "phone_digits": Lead.normalise_phone(client.phone),
        "expiring_soon": soon,
        "lead_obj": getattr(client, "lead", None),
        "client_activity_url": f"/clients/{client.pk}/activity/",
        "reconcile": request.session.pop("reconcile_results", None),
        "documents": client.documents.all(),
        "accounts": client.accounts.select_related("group", "product"),
        "audit": AuditLog.objects.filter(client=client).select_related("actor")[:30],
        "live_symbols": symbol_sets("live", staff=True), "demo_symbols": symbol_sets("demo", staff=True),
        "review_form": review_form, "live_form": live_form, "demo_form": demo_form,
        "doc_statuses": KYCDocument.Status.choices,
        "creds": creds,
        "fake_backend": using_fake_backend(),
        "money_form": StaffTransactionForm(client=client, prefix="tx", initial={"type": pay} if pay else None),
        "can_money": _can_money(request.user), "pay": pay,
        "transactions": client.transactions.select_related("account")[:20],
        "stats": _client_stats(client),
        "managers": _managers(), "can_set_manager": has_role(request.user, "Owner", "Admin"),
        "visits": [dict(v=v, where=ipcountry.describe(v.ip)) for v in
                   AuditLog.objects.filter(client=client, action__in=("client_login", "login_failed", "client_registered", "account_created")).select_related("actor", "account")[:20]],
        "country_flag": ipcountry.flag(ipcountry.code_of_country(client.country)),
    })


@staff_required
def document_download(request, pk):
    if not allowed(request.user, "documents"):
        raise PermissionDenied(refusal("documents"))
    doc = get_object_or_404(KYCDocument, pk=pk)
    log("kyc_document_viewed", actor=request.user, client=doc.client, request=request, detail=doc.get_doc_type_display())
    from core.uploads import serve_upload
    return serve_upload(doc.file, doc.original_name or doc.file.name)


# ---------------------------------------------------------------- transactions

from decimal import Decimal  # noqa: E402

from django.db.models import Sum  # noqa: E402

from .forms import ReviewTransactionForm, StaffTransactionForm  # noqa: E402
from .models import Transaction  # noqa: E402
from .services import account_overview, execute_transaction, reject_transaction, staff_post_transaction  # noqa: E402


@staff_required
def transactions(request):
    status = request.GET.get("status", "pending")
    qs = Transaction.objects.select_related("client__user", "account", "requested_by", "reviewed_by")
    if status:
        qs = qs.filter(status=status)
    totals = {
        "deposits": Transaction.objects.filter(type="deposit", status="completed").exclude(account__kind="demo").aggregate(s=Sum("amount"))["s"] or 0,
        "withdrawals": Transaction.objects.filter(type="withdrawal", status="completed").exclude(account__kind="demo").aggregate(s=Sum("amount"))["s"] or 0,
        "pending": Transaction.objects.filter(status="pending").count(),
    }
    from django.db.models import Count as _Count
    counts = {r["status"]: r["n"] for r in Transaction.objects.values("status").annotate(n=_Count("id"))}
    from django.core.paginator import Paginator
    page = Paginator(qs, 50).get_page(request.GET.get("page"))          # 50 a page; before this, only the newest 200 could ever be seen
    last = page.paginator.num_pages
    nums = sorted({1, 2, last, page.number - 1, page.number, page.number + 1} & set(range(1, last + 1)))
    pages = []
    for n in nums:
        if pages and n - pages[-1] > 1:
            pages.append(None)
        pages.append(n)
    keep = request.GET.copy()
    keep.pop("page", None)
    return render(request, "staff/transactions.html", {
        "rows": page.object_list, "page": page, "pages": pages, "query": keep.urlencode(), "total": page.paginator.count, "status": status, "statuses": Transaction.Status.choices, "totals": totals,
        "review_form": ReviewTransactionForm(),
        "status_tabs": [(v, l, counts.get(v, 0)) for v, l in Transaction.Status.choices], "all_count": sum(counts.values()),
    })


@money_role_required
@require_POST
def transaction_review(request, pk):
    tx = get_object_or_404(Transaction, pk=pk)
    form = ReviewTransactionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Invalid decision.")
        return redirect(safe_next(request, "staff_transactions"))
    try:
        if form.cleaned_data["decision"] == "approve":
            execute_transaction(tx, actor=request.user, note=form.cleaned_data["note"], request=request)
            messages.success(request, f"{tx.get_type_display()} of {tx.amount:.2f} {tx.currency} executed on MT5 (deal {tx.mt5_deal}). "
                             f"Balance now {tx.balance_after:.2f}.")
        else:
            reject_transaction(tx, actor=request.user, note=form.cleaned_data["note"], request=request)
            messages.success(request, "Transaction rejected.")
    except AccountRuleError as exc:
        messages.error(request, str(exc))
    except ManagerServiceError as exc:
        messages.error(request, f"MT5 refused it, transaction marked failed: {exc}")
    return redirect(safe_next(request, "staff_transactions"))


@money_role_required
@require_POST
def staff_post(request, pk):
    client = get_object_or_404(Client, pk=pk)
    form = StaffTransactionForm(request.POST, client=client, prefix="tx")
    if form.is_valid():
        d = form.cleaned_data
        try:
            tx = staff_post_transaction(d["account"], d["type"], Decimal(d["amount"]), method=d["method"],
                                        reference=d["reference"], note=d["note"], actor=request.user, request=request)
            messages.success(request, f"{tx.get_type_display()} of {tx.amount:.2f} {tx.currency} executed (MT5 deal {tx.mt5_deal}). "
                             f"Balance now {tx.balance_after:.2f}.")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        except ManagerServiceError as exc:
            messages.error(request, f"MT5 refused it, transaction marked failed: {exc}")
    else:
        messages.error(request, f"Check the form: {form.errors.as_text()}")
    return redirect("staff_client_detail", pk=pk)


@staff_required
def staff_account_detail(request, pk):
    account = get_object_or_404(TradingAccount.objects.select_related("client__user", "group", "product"), pk=pk)
    overview = account_overview(account)
    from . import history
    extra = history.context(request, account.login)
    if request.GET.get("csv") in ("money", "trades") and extra["history"]:
        return history.csv_response(request, account.login, extra["history"])
    return render(request, "staff/account_detail.html", {
        **extra,
        "symbols": symbols_of(account.group),
        "opened": account.audit.filter(action="account_created").first(),
        "account": account, "o": overview, "transactions": account.transactions.all()[:100],
    })

# ---------------------------------------------------------------- every account on the MT5 server

MT5_USERS_CACHE_KEY = "staff.mt5_users"
MT5_USERS_CACHE_SECONDS = 60
MT5_USERS_PAGE = 100


def _mt5_users_rows():
    """Every login on the server with its balance, read through the Manager API and cached for a minute."""
    from django.core.cache import cache
    from mt5.manager_service import get_manager_service
    from mt5.models import GroupMapping
    data = cache.get(MT5_USERS_CACHE_KEY)
    if data is None:
        from collections import defaultdict
        open_pos = defaultdict(lambda: [0, 0.0])            # login: [open positions, lots]
        positions = []                                       # every open position, for the open positions box

        def keep(p):
            open_pos[p.login][0] += 1
            open_pos[p.login][1] += p.volume_lots
            positions.append({"login": p.login, "ticket": p.ticket, "symbol": p.symbol, "side": p.side, "lots": round(p.volume_lots, 2),
                              "open": p.price_open, "current": p.price_current, "profit": round(p.profit, 2), "swap": round(p.swap, 2)})
        with get_manager_service() as svc:
            server_now = svc.server_time()           # the moment the balances are read, on MT5's clock (deal times use it)
            users = svc.users_in_group("*")
            states = svc.account_states([u.login for u in users])
            for p in svc.positions_in_group("*"):
                keep(p)
            for u in users:      # open trades show in the equity but their positions did not come with the request: ask for this account alone
                st = states.get(u.login)
                if st is not None and abs(st.equity - st.balance - st.credit) > 0.005 and u.login not in open_pos:
                    for p in svc.positions(u.login):
                        keep(p)
        data = {"at": timezone.now(), "rows": [], "positions": positions, "server_now": server_now}
        for u in users:
            st = states.get(u.login)
            count, lots = open_pos.get(u.login, (0, 0.0))
            data["rows"].append({
                "login": u.login, "name": u.name, "email": u.email, "group": u.group, "country": u.country, "phone": u.phone,
                "leverage": u.leverage, "enabled": u.enabled,
                "balance": st.balance if st else u.balance, "equity": st.equity if st else u.equity, "credit": st.credit if st else u.credit,
                # floating P/L as MT5 counts it (profit, swap and commission of the open trades), as on the Live P/L page
                "profit": round(st.equity - st.balance - st.credit, 2) if st else None,
                "positions": count, "lots": round(lots, 2),
                "registration": datetime.fromtimestamp(u.registration, tz=dt_timezone.utc) if u.registration else None,
                "last_access": datetime.fromtimestamp(u.last_access, tz=dt_timezone.utc) if u.last_access else None,
            })
        cache.set(MT5_USERS_CACHE_KEY, data, MT5_USERS_CACHE_SECONDS)
    meta = {m.group.name: m for m in GroupMapping.objects.select_related("group", "product")}
    linked = {a.login: a for a in TradingAccount.objects.select_related("client__user")}
    marked = set(DemoMark.objects.values_list("login", flat=True))          # accounts the Owner said to treat as demo (the account keeps its group in MT5)
    for r in data["rows"]:
        m = meta.get(r["group"])
        r["kind"] = "demo" if r["login"] in marked else (m.kind if m else "")
        r["marked_demo"] = r["login"] in marked
        r["book"] = m.book if m else ""
        r["product"] = m.product if m else None          # None: the group has no product (or is not in Group mapping)
        r["group_pk"] = m.pk if m else None
        r["status"] = "active" if r["enabled"] else "disabled"
        r["currency"] = m.group.currency if m else "USD"
        acc = linked.get(r["login"])
        r["account"] = acc
        r["client"] = acc.client if acc else None
        r["folder"] = r["group"].split("\\")[0] if "\\" in r["group"] else r["group"]
    return data


def _memo_params(request, need_bridge=True):
    """(first, last, book, None) from the address of a memo drill-down request, or (None, None, None, JsonResponse) with the plain answer to give."""
    from datetime import date
    from django.conf import settings
    from django.http import JsonResponse
    from core.models import MONEY_ROLES, has_role
    if not has_role(request.user, *MONEY_ROLES):
        return None, None, None, JsonResponse({"error": "no access"}, status=403)
    dates = []
    for name in ("from", "to"):
        try:
            dates.append(date.fromisoformat(request.GET.get(name, "")))
        except ValueError:
            return None, None, None, JsonResponse({"nodata": "Pick the dates first."})
    if not (dates[0] <= dates[1] and (dates[1] - dates[0]).days < 366):
        return None, None, None, JsonResponse({"nodata": "The dates are not a period of up to a year."})
    book = request.GET.get("book", "").lower()
    if book not in ("a", "b"):
        return None, None, None, JsonResponse({"nodata": "Say which book: a or b."})
    if need_bridge and not (settings.TP_API_URL and settings.TP_USERNAME and settings.TP_PASSWORD and settings.TP_PLATFORM_NAME):
        return None, None, None, JsonResponse({"nodata": "The trade bridge is not set up."})
    return dates[0], dates[1], book, None


@staff_required
def mt5_slippage_orders(request):
    """JSON for the slippage drill-down: the symbols and accounts the slippage of one book was measured on, and the orders (legs added up per client
    order). Read from what the page keeps from the trade bridge, a few days at a time; `left` says how many days are still to read."""
    from django.conf import settings
    from django.http import JsonResponse
    from portal import tp_api
    from portal.bridge import BridgeError
    first, last, book, answer = _memo_params(request)
    if answer is not None:
        return answer
    try:
        summary = tp_api.period_slippage(settings.TP_PLATFORM_NAME, first, last, budget_seconds=5.0)
        detail = tp_api.period_orders(settings.TP_PLATFORM_NAME, first, last, book, budget_seconds=5.0)
    except BridgeError as exc:
        return JsonResponse({"nodata": str(exc)})
    symbols = sorted(({"symbol": k, **v} for k, v in summary["symbols"][book].items()), key=lambda x: (-abs(x["money"]), x["symbol"]))
    accounts = sorted(({"login": k, "money": v} for k, v in summary["logins_book"][book].items()), key=lambda x: (-abs(x["money"]), x["login"]))
    return JsonResponse({"book": book, "totals": summary[book], "symbols": symbols, "accounts": accounts, "orders": detail["orders"], "orders_total": detail["total"],
                         "left": max(summary["left"], detail["left"]), "check": summary["check"]})


@staff_required
def mt5_spread_settings(request):
    """JSON for the spread drill-down: the spread difference of each group's symbol settings, with the deals, lots and the estimated amount on them
    (mt5/markup_report.py; read calls only). Estimated, includes our markup."""
    import calendar
    from datetime import datetime, time as dtime, timezone
    from django.core.cache import cache
    from django.http import JsonResponse
    from mt5 import markup_report as report
    from mt5.admin_service import get_admin_service
    from mt5.manager_service import ManagerServiceError, get_manager_service
    first, last, book, answer = _memo_params(request, need_bridge=False)
    if answer is not None:
        return answer
    key = f"spread.settings.{first}.{last}"
    found = cache.get(key)
    if found is None:
        frm = calendar.timegm(datetime.combine(first, dtime.min, tzinfo=timezone.utc).utctimetuple())
        to = calendar.timegm(datetime.combine(last, dtime.max, tzinfo=timezone.utc).utctimetuple())
        try:
            rows = _mt5_users_rows()["rows"]
            with get_manager_service() as svc:
                deals = svc.deals_in_group("*", frm, to, strict=True)
            accounts = {r["login"]: {"group": r["group"], "book": r["book"], "currency": r["currency"], "kind": r["kind"]} for r in rows}
            wanted = {accounts[d.login]["group"] for d in deals if d.login in accounts and d.action in (0, 1)}
            with get_admin_service() as admin:
                if getattr(admin, "backend", "") != "live":
                    return JsonResponse({"nodata": "The group settings are read from the live MT5 server; this server has none."})
                groups, symbols = report.read_groups(admin.api, wanted), report.read_symbols(admin.api)
        except ManagerServiceError as exc:
            return JsonResponse({"nodata": str(exc)})
        built = report.build(groups, symbols, deals, accounts, report.calibrate(groups, symbols))
        found = {"rows": [{k: r[k] for k in ("symbol", "group", "book", "deals", "lots", "usd", "status", "diff")} for r in built["rows"]], "totals": built["totals"],
                 "left_out": built["left_out"], "label": "estimated, includes our markup"}
        cache.set(key, found, 600)
    wanted_book = book.upper()
    rows = [r for r in found["rows"] if r["book"] == wanted_book]
    return JsonResponse({**found, "rows": rows, "book": wanted_book})


MT5_PICK_MAX = 1000          # the ticked accounts travel in the address, which cannot grow without end


def _picked_logins(text) -> list[int]:
    """The account numbers ticked on the All MT5 accounts page, from ?pick=1001,1002."""
    parts = (p.strip() for p in (text or "").split(","))
    return list(dict.fromkeys(int(p) for p in parts if p.isascii() and p.isdigit() and len(p) <= 18))[:MT5_PICK_MAX]


def _without(params, *names):
    q = params.copy()
    for n in names:
        q.pop(n, None)
    return q.urlencode()


@staff_required
def mt5_slippage(request):
    """JSON for the Slippage memo boxes of the All MT5 accounts page: market orders of the dates against the price when the bridge received them.
    Read from the trade bridge a few days at a time and kept, so the page itself never waits for it. Only roles that handle money may ask."""
    from datetime import date
    from django.conf import settings
    from django.http import JsonResponse
    from core.models import MONEY_ROLES, has_role
    from portal import tp_api
    from portal.bridge import BridgeError
    if not has_role(request.user, *MONEY_ROLES):
        return JsonResponse({"error": "no access"}, status=403)
    dates = []
    for name in ("from", "to"):
        try:
            dates.append(date.fromisoformat(request.GET.get(name, "")))
        except ValueError:
            return JsonResponse({"nodata": "Pick the dates first."})
    first, last = dates
    if not (first <= last and (last - first).days < 366):
        return JsonResponse({"nodata": "The dates are not a period of up to a year."})
    if not (settings.TP_API_URL and settings.TP_USERNAME and settings.TP_PASSWORD and settings.TP_PLATFORM_NAME):
        return JsonResponse({"nodata": "The trade bridge is not set up."})
    try:
        out = tp_api.period_slippage(settings.TP_PLATFORM_NAME, first, last)
    except BridgeError as exc:
        return JsonResponse({"nodata": str(exc)})
    return JsonResponse(out)


@staff_required
@require_POST
def mt5_demo_marks(request):
    """The Owner adds logins to "treat as demo" or removes them. Only the CRM's view changes: nothing is sent to MT5 or the trade bridge."""
    import re
    from django.http import HttpResponseRedirect
    from django.urls import reverse
    from core.parsing import safe_next
    if not _is_owner(request.user):
        raise PermissionDenied("Only the Owner may change this.")
    back = safe_next(request, reverse("staff_mt5_users"))
    if request.POST.get("do") == "remove":
        login = safe_int(request.POST.get("login"), 0, 0)
        mark = DemoMark.objects.filter(login=login).first()
        if mark:
            mark.delete()
            log("demo_mark_removed", actor=request.user, request=request, detail=f"{login} is counted by its group again")
            messages.success(request, f"{login} is counted by its group again (the real accounts if its group is real).")
        return HttpResponseRedirect(back)
    words = [w for w in re.split(r"[\s,;]+", request.POST.get("logins") or "") if w]
    bad = [w for w in words if not (w.isdigit() and 0 < int(w) < 10 ** 10)]
    if not words or bad:
        messages.error(request, "Write the account numbers (logins) separated by a comma or a space" + (f"; not a number: {', '.join(bad[:5])}." if bad else ".") + " Nothing was saved.")
        return HttpResponseRedirect(back)
    note = (request.POST.get("note") or "").strip()[:120]
    added = []
    for w in dict.fromkeys(int(x) for x in words):
        _, new = DemoMark.objects.get_or_create(login=w, defaults={"note": note, "actor": request.user})
        if new:
            added.append(w)
            log("demo_mark_added", actor=request.user, request=request, detail=f"{w} treated as demo: {note}"[:250])
    messages.success(request, (f"Treated as demo from now on: {', '.join(map(str, added))}. They are left out of the real accounts, the totals and the tables; nothing was changed in MT5."
                               if added else "Those accounts were already marked."))
    return HttpResponseRedirect(back)


def _demo_marks(data) -> list:
    """The marked accounts with what MT5 says about each (name and group), for the list on the page."""
    by = {r["login"]: r for r in data["rows"]}
    return [{"login": m.login, "note": m.note, "name": (by.get(m.login) or {}).get("name", ""), "group": (by.get(m.login) or {}).get("group", ""), "found": m.login in by,
             "at": m.created_at} for m in DemoMark.objects.all()]


def _is_owner(user) -> bool:
    from core.models import ROLE_OWNER, has_role
    return has_role(user, ROLE_OWNER)


@staff_required
@require_POST
def mt5_book_split_save(request):
    """The Owner types, changes or clears the split of one MT5 group's B-book result: client / partner %, A-book % (passed to the liquidity provider) and
    B-book % (ours), adding up to 100. It only changes what the All MT5 accounts page shows: no money moves, MT5 and the trade bridge are not touched."""
    from django.urls import reverse
    from core.models import ROLE_OWNER, has_role
    from core.parsing import safe_next
    from mt5.models import MT5Group
    from .models import BookGroupSplit
    from .partner_split import shares
    if not has_role(request.user, ROLE_OWNER):
        raise PermissionDenied("Only the Owner may change a split.")
    back = safe_next(request, reverse("staff_mt5_users"))
    from django.http import HttpResponseRedirect
    redirect = HttpResponseRedirect                  # not shortcuts.redirect: it would take a "?query" address for a view name
    group = (request.POST.get("group") or "").strip()
    if not group or not MT5Group.objects.filter(name=group).exists():
        messages.error(request, "That MT5 group is not known: nothing was saved.")
        return redirect(back)
    old = BookGroupSplit.objects.filter(group_name=group).first()
    before = f"{old.c_pct}/{old.a_pct}/{old.b_pct}" if old else "none"
    if request.POST.get("do") == "clear":
        if old:
            old.delete()
            log("book_split_cleared", actor=request.user, request=request, detail=f"{group}: {before} -> none")
            messages.success(request, f"The split of {group} was removed. The group now shows \"No split set\" unless its partner has a saved run.")
        return redirect(back)
    try:
        c, a, b = shares(request.POST.get("c", ""), request.POST.get("a", ""), request.POST.get("b", ""))
    except AccountRuleError as exc:
        messages.error(request, f"{group}: {exc} Nothing was saved.")
        return redirect(back)
    BookGroupSplit.objects.update_or_create(group_name=group, defaults={"c_pct": c, "a_pct": a, "b_pct": b, "actor": request.user})
    log("book_split_saved", actor=request.user, request=request, detail=f"{group}: {before} -> {c}/{a}/{b} (client/A-book/B-book %)")
    messages.success(request, f"Split of {group} saved: client {c.normalize():f}%, A-book {a.normalize():f}%, B-book {b.normalize():f}%. No money was moved.")
    return redirect(back)


@staff_required
def mt5_users(request):
    from mt5.manager_service import ManagerServiceError
    # a picked MT5 Summary report (read only, not kept). The page then shows the report's own dates, so both sides are the same days.
    report, report_error = None, ""
    if request.method == "POST":
        report, report_error = summary_check.open_report(request.FILES.get("summary"))
        if report:
            get = request.GET.copy()
            get["from"], get["to"] = report["start"].isoformat(), report["end"].isoformat()
            request.GET = get
    error = ""
    try:
        data = _mt5_users_rows()
    except ManagerServiceError as exc:
        error, data = str(exc), {"at": None, "rows": []}
    rows = data["rows"]
    folders = sorted({r["folder"] for r in rows})
    q = (request.GET.get("q") or "").strip().lower()
    folder, kind, linked, sort = request.GET.get("folder", ""), request.GET.get("kind", ""), request.GET.get("linked", ""), request.GET.get("sort", "")
    view, mapped, status = request.GET.get("view", ""), request.GET.get("mapped", ""), request.GET.get("status", "")
    acct_types = [t for t in dict.fromkeys(request.GET.getlist("type")) if t in ACCOUNT_TYPES]     # one or more ticked boxes
    # "Real" is the four book boxes together: Real ticks all four, and all four ticked is Real
    if "real" in acct_types:
        acct_types += [b for b in REAL_BOOK_TYPES if b not in acct_types]
    elif all(b in acct_types for b in REAL_BOOK_TYPES):
        acct_types.insert(0, "real")
    group = (request.GET.get("group") or "").strip()
    period = _period_from(request)
    if view == "crm":           # the two views: accounts of a CRM client (with an email on file) and accounts only on MT5
        linked = "yes"
    elif view == "mt5only":
        linked = "no"
    if q:
        rows = [r for r in rows if q in str(r["login"]) or q in (r["name"] or "").lower() or q in (r["email"] or "").lower() or q in r["group"].lower()
                or (r["client"] and (q in (r["client"].full_name or "").lower() or q in (r["client"].user.email or "").lower()))]
    if folder:
        rows = [r for r in rows if r["folder"] == folder]
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    if linked == "yes":
        rows = [r for r in rows if r["client"]]
    elif linked == "no":
        rows = [r for r in rows if not r["client"]]
    if mapped == "yes":
        rows = [r for r in rows if r["product"]]
    elif mapped == "no":
        rows = [r for r in rows if not r["product"]]
    if status in ("active", "disabled"):
        rows = [r for r in rows if r["status"] == status]
    if acct_types:          # every account that fits any ticked box (for example A-book and demo together)
        rows = [r for r in rows if any(ACCOUNT_TYPES[t][1](r) for t in acct_types)]
    empty = {} if error or linked or status else _empty_groups(data["rows"], acct_types, q, folder, kind, mapped)
    groups = sorted({r["group"] for r in rows} | set(empty))     # the group list shows only the groups of the ticked boxes
    if group and group not in groups:
        group = ""
    if group:
        rows = [r for r in rows if r["group"] == group]
    # accounts ticked on the list: show only those, or leave those out. Everything below (totals, open positions, CSV) follows.
    picked = _picked_logins(request.GET.get("pick"))
    pickmode = request.GET.get("pickmode", "") if picked and request.GET.get("pickmode") in ("only", "hide") else ""
    if pickmode:
        chosen = set(picked)
        rows = [r for r in rows if (r["login"] in chosen) == (pickmode == "only")]
    boxes = {b: request.GET.get(b) == "1" for b in ("credit", "crm", "credmove", "deposit")}   # separate tick boxes
    # the two boxes at the top: accounts that hold credit now, and accounts that deposited in the dates (counted before their own tick)
    with_demo = kind == "demo" or "demo" in acct_types         # demo money is only added up when demo accounts were asked for
    in_total = lambda r: r["currency"] == "USD" and (with_demo or r["kind"] != "demo")      # noqa: E731
    credit_rows = [r for r in rows if (r["credit"] or 0) > 0]
    credit_box = {"accounts": len(credit_rows), "total": round(sum(r["credit"] for r in credit_rows if in_total(r)), 2)}
    deposit_box = None
    if boxes["credit"]:
        rows = [r for r in rows if (r["credit"] or 0) > 0]
    if boxes["crm"]:
        rows = [r for r in rows if r["client"]]
    period_error = ""
    if period:
        from mt5.period import blank, read_period
        # one read of MT5's deals gives this period's figures and the two balance changes after it (the same moment the balances were read)
        found, after_end, after_open, period_error = read_period(*period, until=data.get("server_now"))
        for r in rows:
            r["period"] = found.get(r["login"], blank())
        if boxes["credmove"]:
            rows = [r for r in rows if r["period"]["credit_in"] or r["period"]["credit_out"]]
        deposit_rows = [r for r in rows if r["period"]["deposits"] > 0]
        deposit_box = {"accounts": len(deposit_rows), "total": round(sum(r["period"]["deposits"] for r in deposit_rows if in_total(r)), 2)}
        if boxes["deposit"]:
            rows = deposit_rows
        # each account's balance as a statement: opening balance + deposits - withdrawals + closed P/L + other = closing balance.
        # Opening and closing come from today's figures minus everything MT5 booked after that moment.
        from datetime import datetime as _dt, time as _time
        from mt5.period import balance_statement
        day_start = _dt.combine(period[0], _time.min, tzinfo=dt_timezone.utc)
        day_end = _dt.combine(period[1], _time.max, tzinfo=dt_timezone.utc)
        zero = {"balance": 0.0, "credit": 0.0}
        for r in rows:
            ch, op = after_end.get(r["login"], zero), after_open.get(r["login"], zero)
            found_one = balance_statement(r["balance"], r["registration"], ch["balance"], op["balance"], r["period"], day_start, day_end)
            if found_one is None:
                r["close"] = None                                   # the account was opened after the last day
                continue
            opening, close, other = found_one
            r["close"] = {"balance": close, "credit": round((r["credit"] or 0) - ch["credit"], 2), "open": opening, "other": other}
    keys = {"balance": lambda r: -(r["balance"] or 0), "top_balance": lambda r: -(r["balance"] or 0), "equity": lambda r: -(r["equity"] or 0), "login": lambda r: r["login"],
            "name": lambda r: (r["name"] or "").lower(), "group": lambda r: r["group"], "last": lambda r: -(r["last_access"].timestamp() if r["last_access"] else 0),
            "registered": lambda r: -(r["registration"].timestamp() if r["registration"] else 0),
            "positions": lambda r: (-(r.get("positions") or 0), -(r.get("lots") or 0)), "credit": lambda r: -(r["credit"] or 0),
            "money": lambda r: -(r.get("money") or 0), "close": lambda r: (r.get("close") is None, -((r.get("close") or {}).get("balance") or 0)), "pl": lambda r: -(r.get("period", {}).get("pl") or 0), "pl_low": lambda r: (r.get("period", {}).get("pl") or 0)}
    # nothing picked: with dates the biggest loser is on top and the biggest winner at the bottom, without dates the highest balance.
    # "balance" and "pl_low" are those same orders (older links carry them); "top_balance" keeps the balance order with dates.
    if sort == "balance" or sort not in keys or (period and sort == "pl_low"):
        sort = ""
    rows.sort(key=keys[sort or ("pl_low" if period else "balance")])
    with_demo = kind == "demo" or "demo" in acct_types         # demo money is only added up when demo accounts were asked for
    usd = [r for r in rows if r["currency"] == "USD" and (with_demo or r["kind"] != "demo")]
    totals = {"accounts": len(rows), "linked": sum(1 for r in rows if r["client"]), "balance": sum(r["balance"] or 0 for r in usd),
              "equity": sum(r["equity"] or 0 for r in usd), "credit": sum(r["credit"] or 0 for r in usd), "non_usd": sum(1 for r in rows if r["currency"] != "USD"),
              "profit": sum(r.get("profit") or 0 for r in usd), "mt5only": sum(1 for r in rows if not r["client"]),
              "positions": sum(r.get("positions") or 0 for r in rows), "in_market": sum(1 for r in rows if r.get("positions")),
              "lots": round(sum(r.get("lots") or 0 for r in rows), 2)}
    # the open positions of the accounts in this view: per symbol, and the list (largest profit or loss first)
    shown = {r["login"]: r for r in rows}
    open_list = [dict(p, name=(shown[p["login"]]["client"].full_name if shown[p["login"]]["client"] else shown[p["login"]]["name"]) or "",
                      group=shown[p["login"]]["group"], currency=shown[p["login"]]["currency"])
                 for p in data.get("positions", []) if p["login"] in shown]
    by_symbol = {}
    for p in open_list:
        s_ = by_symbol.setdefault(p["symbol"], {"symbol": p["symbol"], "positions": 0, "accounts": set(), "buy": 0.0, "sell": 0.0, "profit": 0.0})
        s_["positions"] += 1
        s_["accounts"].add(p["login"])
        s_[p["side"] if p["side"] in ("buy", "sell") else "buy"] += p["lots"]
        s_["profit"] += p["profit"] + p["swap"]
    open_symbols = sorted(({**v, "accounts": len(v["accounts"]), "buy": round(v["buy"], 2), "sell": round(v["sell"], 2), "net": round(v["buy"] - v["sell"], 2),
                            "profit": round(v["profit"], 2)} for v in by_symbol.values()), key=lambda v: -(v["buy"] + v["sell"]))
    open_list.sort(key=lambda p: -abs(p["profit"] + p["swap"]))
    # the open trades behind the floating P/L total (same accounts: USD, demo left out unless ticked)
    totals.update({"usd_positions": sum(r.get("positions") or 0 for r in usd), "usd_in_market": sum(1 for r in usd if r.get("positions")),
                   "usd_lots": round(sum(r.get("lots") or 0 for r in usd), 2)})
    if period:
        for k in ("pl", "deposits", "withdrawals", "credit_in", "credit_out", "trades", "gross", "swap", "commission", "fees"):
            totals["period_" + k] = round(sum((r.get("period") or {}).get(k) or 0 for r in usd), 2)
        totals["period_net"] = round(totals["period_deposits"] - totals["period_withdrawals"], 2)
        # client money: deposits - withdrawals + closed P/L + live floating P/L of the open trades now
        totals["money"] = round(totals["period_net"] + totals["period_pl"] + totals["profit"], 2)
        for r in rows:
            f = r["period"]
            r["money"] = round(f["deposits"] - f["withdrawals"] + f["pl"] + (r.get("profit") or 0), 2)
        totals["period_pl_abs"] = abs(totals["period_pl"])
        totals["period_net_abs"] = abs(totals["period_net"])
        totals["period_credit_net"] = round(totals["period_credit_in"] - totals["period_credit_out"], 2)
        totals["period_credit_net_abs"] = abs(totals["period_credit_net"])
        totals["period_days"] = (period[1] - period[0]).days + 1
        closed_rows = [r for r in usd if r.get("close")]
        totals["close_balance"] = round(sum(r["close"]["balance"] for r in closed_rows), 2)
        totals["close_credit"] = round(sum(r["close"]["credit"] for r in closed_rows), 2)
        for k in ("open", "other"):
            totals["close_" + k] = round(sum(r["close"][k] for r in closed_rows), 2)
        for k in ("deposits", "withdrawals", "pl"):
            totals["close_" + k] = round(sum(r["period"][k] for r in closed_rows), 2)
        totals["close_pl_abs"], totals["close_other_abs"] = abs(totals["close_pl"]), abs(totals["close_other"])   # shown after a + or - sign
        totals["close_company_pl"] = round(-totals["close_pl"], 2) + 0.0          # the company's result: only the other side of the clients' trading result; client money is not in it
        for k, name in (("gross", "gross"), ("swap", "swap")):          # the three lines of the clients' trading result, of the same accounts
            totals["close_" + k] = round(sum(r["period"][name] for r in closed_rows), 2)
        totals["close_commission_all"] = round(sum(r["period"]["commission"] + r["period"]["fees"] for r in closed_rows), 2)
        totals["close_accounts"] = len(closed_rows)
        totals["close_is_now"] = period[1] >= timezone.localdate()          # the last day is today: the closing balance is the balance now
        totals["close_later"] = sum(1 for r in usd if "close" in r and r["close"] is None)
    # a mixed account (or one whose book is not set): the A-book and B-book lots come from the legs the trade bridge sent to each book, 100% of each
    bridge_split = _apply_bridge_split(usd, period) if period and not period_error else None
    # A-book / B-book % of each account, when dates are picked or the mixed A/B box is ticked
    ab = _book_split(rows, usd, period, data.get("server_now")) if period or "real_mixed" in acct_types else None
    # the closed trading of the dates, split by book: what to settle with the liquidity provider and what is the broker's own
    money = _book_money([r for r in usd if r.get("close")], usd, ab["unknown"], data.get("positions")) if period and not ab["error"] else None
    lp_costs = _lp_costs(period) if money and not money.get("unknown") else None
    every = data["rows"]
    views = {"all": len(every), "crm": sum(1 for r in every if r["client"]), "mt5only": sum(1 for r in every if not r["client"])}
    settlement = _settlement([r for r in usd if r.get("close")]) if period and not period_error else None
    if settlement:             # every account of the server is either a line of the table or named here with the reason it is not
        settlement["left_out"] = _left_out(every, {r["login"] for r in rows}, {x["login"] for x in settlement["rows"]}, period)
        settlement["server_accounts"] = len(every)
    if request.GET.get("export") == "settlement" and settlement:
        from django.conf import settings as dj
        from portal import tp_api
        slip = ({}, False)
        if dj.TP_API_URL and dj.TP_USERNAME and dj.TP_PASSWORD and dj.TP_PLATFORM_NAME:
            kept = tp_api.period_slippage(dj.TP_PLATFORM_NAME, period[0], period[1], budget_seconds=0)          # only what is already kept: no bridge call here
            slip = (kept["logins"], kept["left"] == 0)
        return _export_settlement(request, settlement, period, slip)
    book_side = request.GET.get("book", "").lower()
    memo_kind = request.GET.get("memo", "")
    book_view = memo_view = None
    if period and settlement and not period_error and book_side in ("a", "b") and memo_kind in ("spread", "slippage"):      # the symbols and accounts a memo was measured on
        from . import mt5_books
        name_of = lambda r: ((r["client"].full_name or r["client"].user.username) if r["client"] else r["name"]) or ""     # noqa: E731
        memo_view = mt5_books.spread_detail([r for r in usd if r.get("close")], book_side, name_of) if memo_kind == "spread" else {"kind": "slippage", "side": book_side, "label": mt5_books.SIDE_NAMES[book_side]}
        if memo_kind == "spread" and request.GET.get("export") == "memo":
            return _export_lines(request, mt5_books.spread_csv_rows(memo_view, period), f"mt5-{book_side}-book-spread-{period[0]:%Y-%m-%d}_to_{period[1]:%Y-%m-%d}.csv", "spread memo")
    elif period and settlement and not period_error and book_side in ("a", "b"):          # the A-book or B-book table, opened from the summary block
        from . import mt5_books
        book_view = mt5_books.book_table([r for r in usd if r.get("close")], book_side, lambda r: ((r["client"].full_name or r["client"].user.username) if r["client"] else r["name"]) or "")
        kept = _kept_slippage(period)
        mt5_books.with_slippage(book_view, kept["logins_book"][book_side] if kept else None, bool(kept) and kept["left"] == 0)
        if book_side == "b":
            # one line for each pure B-book account with own money, excess loss and credit; built from the deals already read for this request
            closed_now = [r for r in usd if r.get("close")]
            only_b = bool(closed_now) and all(r["book"] == "B" for r in closed_now)
            book_view["breakdown"] = mt5_books.b_breakdown(book_view, period, money["b"]["net"] if money else None, totals.get("close_balance") if only_b else None)
            if request.GET.get("export") == "bbreak":
                return _export_lines(request, mt5_books.breakdown_csv_rows(book_view["breakdown"], period), f"mt5-b-book-breakdown-{period[0]:%Y-%m-%d}_to_{period[1]:%Y-%m-%d}.csv", "B-book breakdown")
            # the B-book result by group, divided with the split saved in the CRM (read only)
            book_view["split"] = mt5_books.split_table(book_view, mt5_books.read_splits([x["login"] for x in book_view["rows"]]), money["b"]["net"] if money else None,
                                                       mt5_books.read_group_splits())
            if request.GET.get("export") == "split":
                return _export_lines(request, mt5_books.split_csv_rows(book_view["split"], period), f"mt5-b-book-split-{period[0]:%Y-%m-%d}_to_{period[1]:%Y-%m-%d}.csv", "B-book split by group")
        if request.GET.get("export") == "book":
            return _export_book(request, book_view, period)
    if request.GET.get("export") == "csv":
        return _export_mt5_users(request, rows, usd, totals, period, acct_types, data, with_demo, ab)
    per = 100_000 if request.GET.get("per") == "all" else MT5_USERS_PAGE
    page = safe_int(request.GET.get("page"), 1, 1)
    pages = max((len(rows) + per - 1) // per, 1)
    page = min(page, pages)
    # commission, swap and fees against the report: differences are flagged, no figure on the page is moved or changed
    summary, other_notes = None, []
    if request.method == "POST":
        summary = {"error": report_error or error} if report_error or error else summary_check.check(report, data)
        if period and not period_error and "rows" in summary:
            other_notes = summary_check.other_notes(summary, {r["login"] for r in usd if r.get("close")})
        if settlement and report and "rows" in summary:
            summary["logins"] = summary_check.logins(report["accounts"], settlement["rows"], settlement["left_out"])
    query = request.GET.copy(); query.pop("page", None)
    by_group = request.GET.get("by") == "group"                  # the "By group" tab: one line a group instead of one a login
    group_rows = _group_rows(rows, period) if by_group else []
    group_sums = {k: round(sum(g[k] for g in group_rows if not g["demo"] and g["currency"] == "USD"), 2) + 0.0 for k in ("a_result", "b_result")}      # like the other totals: USD, demo left out
    every_group = request.GET.copy()
    for name in ("by", "type", "group", "page"):                 # that tab starts with every group, whatever book boxes were ticked
        every_group.pop(name, None)
    every_group["by"] = "group"
    return render(request, "staff/mt5_users.html", {
        "by_group": by_group, "group_rows": group_rows, "group_sums": group_sums, "by_group_query": every_group.urlencode(),
        "group_query": _without(request.GET, "by", "group", "page"), "client_count": len({r["client"].pk for r in rows if r["client"]}),
        "rows": rows[(page - 1) * per: page * per], "totals": totals, "views": views, "view": view, "mapped": mapped, "status": status,
        "per_all": per != MT5_USERS_PAGE, "view_query": _without(request.GET, "view", "linked", "page", "by"), "all_count": len(data["rows"]), "at": data["at"], "error": error,
        "folders": folders, "q": request.GET.get("q", ""), "folder": folder, "kind": kind, "linked": linked, "sort": sort,
        "page": page, "pages": pages, "page_range": range(1, pages + 1), "base_query": query.urlencode(),
        "crm_total": Client.objects.count(),
        "acct_types": acct_types, "group": group, "groups": groups, "group_books": {**{r["group"]: r["book"] for r in data["rows"]}, **empty}, "empty_groups": empty, "group_empty": group in empty,
        "account_types": [(k, label, sum(1 for r in data["rows"] if test(r))) for k, (label, test) in ACCOUNT_TYPES.items()],
        "period": period, "period_error": period_error, "date_from": request.GET.get("from", ""), "date_to": request.GET.get("to", ""),
        "type_query": _without(request.GET, "type", "page"), "boxes": boxes,
        "export_query": _without(request.GET, "page", "export", "per"), "book_query": _without(request.GET, "page", "export", "per", "book"), "credit_box": credit_box, "deposit_box": deposit_box, "credit_link": _box_link(request, "credit"), "deposit_link": _deposit_link(request, period),
        "open_symbols": open_symbols, "open_list": open_list[:300], "open_total": len(open_list),
        "open_buy": round(sum(v["buy"] for v in open_symbols), 2), "open_sell": round(sum(v["sell"] for v in open_symbols), 2),
        "open_profit": round(sum(v["profit"] for v in open_symbols), 2), "with_demo": with_demo, "ab": ab, "money": money, "lp_costs": lp_costs, "bridge_split": bridge_split, "settlement": settlement, "book_view": book_view, "book_side": book_side, "can_split_edit": _is_owner(request.user), "is_owner": _is_owner(request.user),
        "demo_marks": _demo_marks(data), "memo_view": memo_view,
        "summary": summary, "other_notes": other_notes, "pickmode": pickmode, "pick": ",".join(map(str, picked)) if pickmode else "", "picked_count": len(picked) if pickmode else 0,
        "unpick_query": _without(request.GET, "pick", "pickmode", "page"), "pick_max": MT5_PICK_MAX,
    })


def _empty_groups(all_rows, acct_types, q, folder, kind, mapped) -> dict:
    """{name: book} of the groups on the server that hold no account, narrowed like the accounts are. They are in the group list too:
    looking for one must not read as if it did not exist."""
    from mt5.models import GroupMapping
    occupied = {r["group"] for r in all_rows}
    out = {}
    for m in GroupMapping.objects.filter(group__present_in_last_import=True).select_related("group", "product"):
        name = m.group.name
        like_an_account = {"group": name, "kind": m.kind, "book": m.book}
        if (name in occupied or (q and q not in name.lower()) or (folder and name.split("\\")[0] != folder) or (kind and m.kind != kind)
                or (mapped == "yes" and not m.product) or (mapped == "no" and m.product)
                or (acct_types and not any(ACCOUNT_TYPES[t][1](like_an_account) for t in acct_types))):
            continue
        out[name] = m.book
    return out


AB_DEFAULT_DAYS = 30


def _shares(a_lots: float, lots: float) -> dict:
    a_pct = 100.0 * a_lots / lots if lots else 0.0
    return {"a_lots": round(a_lots, 2), "b_lots": round(lots - a_lots, 2), "lots": round(lots, 2), "a_pct": a_pct, "b_pct": 100.0 - a_pct if lots else 0.0}


def _book_split(rows, counted, period, server_now) -> dict:
    """Give each row r["ab"], its A-book and B-book share of the lots traded, and return the same for the counted rows together.

    Group mapping decides an A-book account (100% A) and a B-book account (100% B, and nothing about it is flagged: the broker's B-book groups
    never go to the provider, whatever price MT5 wrote on the deal). A mixed or unmapped account is measured: a deal counts as
    A-book when MT5 recorded the liquidity provider's price on it (the bridge itself gives the CRM no figures). A-book lots without that price
    are reported so the bridge's rules can be checked. Dates: the picked ones, else the last 30 days."""
    from datetime import timedelta
    from mt5.period import figures
    if period:
        start, end = period
    else:
        end = timezone.localdate()
        start = end - timedelta(days=AB_DEFAULT_DAYS - 1)
    found, error = figures(start, end, until=server_now)
    # no provider price on any deal at all: a mixed account cannot be measured, so nothing is shown rather than "100% B-book"
    recorded = any(f["a_lots"] for f in found.values())
    a_total = lots_total = a_without_price = 0.0
    unknown, others = False, 0
    counted_logins = {r["login"] for r in counted}
    for r in rows:
        r["ab"], r["ab_unknown"] = None, False
        f = found.get(r["login"])
        if not f or not f["lots"]:
            continue
        lots, priced = f["lots"], f["a_lots"]
        a_lots = lots if r["book"] == "A" else 0.0 if r["book"] == "B" else priced if recorded else None
        odd = lots - priced if r["book"] == "A" and recorded else 0.0                                    # A-book, but no provider price
        r["ab_unknown"] = a_lots is None
        if a_lots is not None:
            r["ab"] = {**_shares(a_lots, lots), "by_group": r["book"] in ("A", "B"), "odd": round(odd, 2)}
        if r["currency"] != "USD":       # cent and other-currency accounts have smaller lots: shown on their row, not added to the total
            others += 1
        elif r["login"] in counted_logins:
            unknown = unknown or a_lots is None
            a_total += a_lots or 0.0
            lots_total += lots
            a_without_price += odd
    return {"start": start, "end": end, "picked": period is not None, "error": error, "unknown": unknown, "others": others,
            "a_without_price": round(a_without_price, 2), **_shares(a_total, lots_total)}


def _group_rows(rows, period) -> list[dict]:
    """The accounts in view added up for each MT5 group, every book together. With dates the group whose clients lost most is on top,
    without dates the one holding the most balance."""
    out = {}
    for r in rows:
        g = out.get(r["group"])
        if g is None:
            g = out[r["group"]] = {"group": r["group"], "book": r["book"], "currency": r["currency"], "demo": _is_demo(r), "accounts": 0,
                                   "people": set(), "positions": 0, "balance": 0.0, "credit": 0.0, "equity": 0.0, "profit": 0.0,
                                   "deposits": 0.0, "withdrawals": 0.0, "pl": 0.0, "money": 0.0, "a_lots": 0.0, "lots": 0.0, "unknown": False, "a_result": 0.0, "b_result": 0.0}
        g["accounts"] += 1
        if r["client"]:
            g["people"].add(r["client"].pk)
        for key in ("positions", "balance", "credit", "equity", "profit"):
            g[key] += r.get(key) or 0
        if period:
            for key in ("deposits", "withdrawals", "pl"):
                g[key] += r["period"][key]
            g["money"] += r["money"]
            f = r["period"]                                           # the trading result (profit + swap + commission + fees) that went to each book, as in the summary block
            whole = f["gross"] + f["swap"] + f["commission"] + f["fees"]
            on_a = whole if r["book"] == "A" else 0.0 if r["book"] == "B" else f["a_gross"] + f["a_swap"] + f["a_commission"]
            g["a_result"] += on_a
            g["b_result"] += whole - on_a
        split = r.get("ab")
        if split:
            g["a_lots"] += split["a_lots"]
            g["lots"] += split["lots"]
        g["unknown"] = g["unknown"] or r.get("ab_unknown", False)
    for g in out.values():
        g["clients"] = len(g.pop("people"))
        for key in ("balance", "credit", "equity", "profit", "deposits", "withdrawals", "pl", "money", "a_result", "b_result"):
            g[key] = round(g[key], 2) + 0.0
        g["ab"] = _shares(g["a_lots"], g["lots"]) if g["lots"] and not g["unknown"] else None
    order = (lambda g: (g["pl"], g["group"])) if period else (lambda g: (-g["balance"], g["group"]))
    return sorted(out.values(), key=order)


def _apply_bridge_split(usd, period):
    """Mixed accounts (and accounts whose book is not set) are split between the books by what the trade bridge did with their orders: the legs it sent to an A-book
    liquidity provider are A-book, the legs it kept are B-book, so 100% of the account is in one book or the other. MT5 shows one accumulated deal for an order and gives it
    a provider price even when part of it stayed with us, so MT5's own price cannot tell the books apart. Each A-part figure of the account (lots, profit, swap, commission,
    fees, spread, markup) is the whole figure times the bridge's share of lots; the B part is the rest, so A + B stays exactly the account.
    Returns True when the bridge's legs were used, False when an account had to stay split by MT5's price (the bridge was not read yet), None when no account needs it."""
    todo = [r for r in usd if r.get("period") and r.get("book") not in ("A", "B") and r["period"]["lots"]]
    if not todo:
        return None
    kept = _kept_slippage(period)
    if not kept or kept["left"]:
        return False
    lots, done = kept.get("logins_lots") or {"a": {}, "b": {}}, True
    for r in todo:
        a_lots, b_lots = lots["a"].get(str(r["login"]), 0.0), lots["b"].get(str(r["login"]), 0.0)
        if a_lots + b_lots <= 0:
            done = False                                  # the bridge has no leg of this account: it stays split by MT5's provider price
            continue
        share, f = a_lots / (a_lots + b_lots), r["period"]
        f["a_lots"], f["a_gross"], f["a_swap"] = f["lots"] * share, f["gross"] * share, f["swap"] * share
        f["a_commission"], f["a_fees"] = (f["commission"] + f["fees"]) * share, f["fees"] * share
        f["a_spread"] = f["spread"] * share
        f["b_kept"], f["a_kept"] = f["a_kept"] * (1 - share), f["a_kept"] * share         # the markup MT5 measured on the account, split the same way
        f["bridge_share_a"] = share
        for sym in f.get("symbols", {}).values():
            sym["a_lots"], sym["a_spread"], sym["a_deals"] = sym["lots"] * share, sym["spread"] * share, round(sym["deals"] * share)
    return done


def _book_money(closed, usd, unknown, positions=None) -> dict:
    """The dates' closed trading of these accounts split into A-book and B-book, the same way as the %: Group mapping decides A-book and B-book
    accounts, a mixed one is split deal by deal. A-book plus B-book is exactly the trading result of the balance card above."""
    from mt5.tradecosts import TRUST_AT
    keys = ("lots", "gross", "swap", "commission")
    a, b = dict.fromkeys(keys, 0.0), dict.fromkeys(keys, 0.0)
    kept = kept_b = 0.0     # kept over the LP price: on the A-book deals, and on the deals of B-book groups that MT5 also gave a provider price
    spread_a = spread_b = spread_lots = lots = 0.0          # spread paid: shown beside the sum, not in it (it is inside the trade profit)
    tested = agreed = 0
    groups = {}          # the same spread and lots for each MT5 group, kept apart for the A-book and the B-book part of it
    members = {"a": set(), "b": set()}     # the lines of the A-book and B-book tables: every account of a book's group, and the part of a mixed account that traded
    for r in closed:
        f, book = r["period"], r["book"]
        everything = (f["lots"], f["gross"], f["swap"], f["commission"] + f["fees"])
        covered = everything if book == "A" else (0.0,) * 4 if book == "B" else (f["a_lots"], f["a_gross"], f["a_swap"], f["a_commission"])
        for key, part, whole in zip(keys, covered, everything):
            a[key] += part
            b[key] += whole - part
        kept += 0.0 if book == "B" else f["a_kept"]
        kept_b += f["a_kept"] if book == "B" else f.get("b_kept", 0.0)
        on_a = f["spread"] if book == "A" else 0.0 if book == "B" else f["a_spread"]
        spread_a, spread_b = spread_a + on_a, spread_b + f["spread"] - on_a
        spread_lots, lots = spread_lots + f["spread_lots"], lots + f["lots"]
        tested, agreed = tested + f["tested"], agreed + f["agreed"]
        g = groups.setdefault(r["group"], {"a": {"lots": 0.0, "spread": 0.0, "logins": set()}, "b": {"lots": 0.0, "spread": 0.0, "logins": set()}, "book": book})
        a_lots = f["lots"] if book == "A" else 0.0 if book == "B" else f["a_lots"]
        if book in ("A", "B"):
            members[book.lower()].add((str(r["login"]), r["group"]))
        for side, side_lots, side_spread in (("a", a_lots, on_a), ("b", f["lots"] - a_lots, f["spread"] - on_a)):
            g[side]["lots"] += side_lots
            g[side]["spread"] += side_spread
            if side_lots or side_spread:
                g[side]["logins"].add(str(r["login"]))
                members[side].add((str(r["login"]), r["group"]))
    for side in (a, b):
        side["net"] = side["gross"] + side["swap"] + side["commission"]
        for key in (*keys, "net"):
            side[key] = round(side[key], 2) + 0.0
    trusted = bool(tested) and agreed / tested >= TRUST_AT
    a["spread"], b["spread"] = round(spread_a, 2) + 0.0, round(spread_b, 2) + 0.0
    spread_share = 100.0 * spread_lots / lots if lots else 100.0        # how much of the lots had a quote to work it out from
    # the provider's side of the A-book trades: what the clients made, plus the difference between their price and the provider's
    with_lp = round(a["gross"] + (kept if trusted else 0.0), 2) + 0.0
    floating = {"a": 0.0, "b": 0.0, "mixed": 0.0}
    for r in usd:
        floating["a" if r["book"] == "A" else "b" if r["book"] == "B" else "mixed"] += r.get("profit") or 0.0
    by_group = [{"group": name, "side": side, "mixed": g["book"] not in ("A", "B"), "lots": round(g[side]["lots"], 2) + 0.0, "spread": round(g[side]["spread"], 2) + 0.0,
                 "logins": ",".join(sorted(g[side]["logins"]))}
                for name, g in sorted(groups.items()) for side in ("a", "b") if g[side]["logins"]]
    by_group.sort(key=lambda x: (x["side"], -x["spread"], x["group"]))                      # A-book groups first, the biggest spread on top
    # swap MT5 has charged so far on trades that are still open: it is booked in a deal only when the trade closes, so it is not in the Swap column above
    open_swap = {"a": 0.0, "b": 0.0, "mixed": 0.0}
    book_of = {r["login"]: r["book"] for r in usd}
    for p in positions or ():
        if p["login"] in book_of:
            open_swap["a" if book_of[p["login"]] == "A" else "b" if book_of[p["login"]] == "B" else "mixed"] += p.get("swap") or 0.0
    for side, book_totals in (("a", a), ("b", b)):
        book_totals["accounts"] = len(members[side])
        book_totals["groups"] = len({group for _, group in members[side]})
    return {"a": a, "b": b, "by_group": by_group, "combined": round(a["net"] + b["net"], 2) + 0.0, "unknown": unknown, "trusted": trusted, "spread_share": spread_share, "kept": round(kept, 2) + 0.0, "kept_b": round(kept_b, 2) + 0.0, "kept_total": round(kept + kept_b, 2) + 0.0, "with_lp": with_lp, "with_lp_abs": abs(with_lp),
            "yours": -b["net"] + 0.0, "yours_abs": abs(b["net"]), "floating": {k: round(v, 2) + 0.0 for k, v in floating.items()},
            "open_swap": {k: round(v, 2) + 0.0 for k, v in open_swap.items()}}


SETTLEMENT_HEAD = ["Login", "Name", "Book", "Deposits", "Withdrawals", "Trade profit", "Swap", "Commission (fees included)", "Other", "Balance at start", "Balance at end",
                   "Client result", "Company result", "Spread (memo)"]


SETTLEMENT_KEYS = ("deposits", "withdrawals", "gross", "swap", "commission", "comm_only", "fees", "credit_in", "credit_out", "lots", "other", "plug", "open", "close", "result", "company", "spread", "diff")


def _settlement(closed) -> dict:
    """One line for each account that has a balance at both ends of the dates, and the total line of the same accounts, so the table adds up to the
    balance card above it: opening + deposits - withdrawals + client result + other = closing. The client result is trade profit + swap +
    commission (fees included); the company's result is the other side of it. The spread is a memo: it is already in the trade profit."""
    book_names = {"A": "A-book", "B": "B-book", "mixed": "Mixed A/B"}
    out = []
    for r in closed:
        f, cl = r["period"], r["close"]
        c = r["client"]
        other = f.get("other_deals", cl["other"])                      # counted from MT5's own deals; the balancing figure is kept apart as "plug"
        walk = cl["open"] + f["deposits"] - f["withdrawals"] + f["pl"] + other
        out.append({"login": r["login"], "name": ((c.full_name or c.user.username) if c else r["name"]) or "", "book": book_names.get(r["book"], "Book not set"), "group": r["group"],
                    "deposits": f["deposits"], "withdrawals": f["withdrawals"], "gross": f["gross"], "swap": f["swap"], "commission": f["commission"] + f["fees"],
                    "comm_only": f["commission"], "fees": f["fees"], "credit_in": f["credit_in"], "credit_out": f["credit_out"], "lots": f["lots"],
                    "other": other, "plug": cl["other"], "open": cl["open"], "close": cl["balance"], "result": f["pl"], "company": -f["pl"], "spread": f["spread"],
                    "diff": round(cl["balance"] - walk, 2) + 0.0})
    keys = SETTLEMENT_KEYS
    total = {k: round(sum(x[k] for x in out), 2) + 0.0 for k in keys}
    bad = [{"login": x["login"], "diff": x["diff"]} for x in out if abs(x["diff"]) >= 0.005]
    return {"rows": out, "total": total, "keys": keys, "bad": bad}


def _left_out(every, shown, in_table, period) -> list[dict]:
    """The accounts of the MT5 server that are not a line of the settlement table, each with the reason, so nothing is dropped without a word:
    every = all accounts read from MT5, shown = the logins left after the filters of the page, in_table = the logins of the table."""
    out = []
    for r in every:
        if r["login"] in in_table:
            continue
        if r["login"] not in shown:
            code, why = "filter", "hidden by a filter or tick on this page (search, folder, type, group, status or a box): clear them to see it in the table"
        elif r["currency"] != "USD":
            code, why = "currency", f"{r['currency'] or 'non-USD'} account: the table adds up USD accounts only"
        elif r["kind"] == "demo":
            code, why = "demo", ("marked as demo by the Owner (Treat accounts as demo)" if r.get("marked_demo") else "demo account (its group is a demo group)") + ": left out of every total unless Demo is ticked"
        elif r.get("close", 0) is None:
            reg = r["registration"]
            code, why = "after", (f"opened on {reg:%d %b %Y}, after the last day ({period[1]:%d %b %Y}): it had no balance in these days" if reg else
                                  f"opened after the last day ({period[1]:%d %b %Y}): it had no balance in these days")
        else:
            code, why = "other", "not in the table for a reason this page does not know: tell the developer"
        out.append({"login": r["login"], "name": r["name"] or "", "group": r["group"], "currency": r["currency"], "balance": r["balance"], "equity": r["equity"],
                    "registration": r["registration"], "code": code, "reason": why})
    out.sort(key=lambda x: x["login"])
    return out


def _lp_costs(period):
    """What the liquidity provider's own accounts (the coverage accounts in .env) show for the same dates: balance at the start and at the end, swap, commission and
    fees they were charged, and the trading result. Only what the collector has kept (this page never starts MT5); a period not kept yet is asked for.
    None when no coverage account is set."""
    from mt5 import coverage_eod
    try:
        res = coverage_eod.period_figures(period[0], period[1], ask_collector=True, saved_only=True)
    except Exception:                                  # an unreadable file must not take the page down
        return None
    try:                                               # the PrimeXM B2B account is no MT5 account: its line comes from the stored statement (database only)
        from mt5 import primexm_page
        px = primexm_page.lp_row(period[0], period[1])
    except Exception:
        px = None
    if px:
        res["rows"].append(px)
        res["totals"] = coverage_eod.totals(res["rows"])
    if not res["rows"]:
        return None
    for r in res["rows"]:                              # the balance must add up: start + deposits - withdrawals + other + net result = end (this is what makes an opening balance checkable)
        if r.get("ok"):
            gap = round(r["opening_balance"] + r["deposits"] - r["withdrawals"] + r["other"] + r["net_result"] - r["closing_balance"], 2)
            r["gap"] = 0.0 if abs(gap) <= 0.02 else gap + 0.0                      # each figure is rounded to cents on its own: a cent or two is rounding, not a gap
    t = res["totals"]
    t["gap"] = round(sum(r["gap"] for r in res["rows"] if r.get("ok") and r.get("currency") == "USD"), 2) + 0.0
    return res


def _kept_slippage(period):
    """The slippage the page has already kept from the bridge for these dates (no call to the bridge here), or None when there is no bridge."""
    from django.conf import settings as dj
    from portal import tp_api
    if not (dj.TP_API_URL and dj.TP_USERNAME and dj.TP_PASSWORD and dj.TP_PLATFORM_NAME):
        return None
    return tp_api.period_slippage(dj.TP_PLATFORM_NAME, period[0], period[1], budget_seconds=0)


def _export_lines(request, lines, name, what):
    """Lines of cells as a CSV file that Excel opens correctly (UTF-8 with a mark at the start). Only roles that handle money may download it."""
    import csv
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponse
    from core.models import MONEY_ROLES, has_role
    from core.parsing import spreadsheet_row
    if not has_role(request.user, *MONEY_ROLES):
        raise PermissionDenied("Only staff who handle money may download this report.")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response.write("\ufeff")
    w = csv.writer(response)
    for line in lines:
        w.writerow(spreadsheet_row(line) if line else [])
    log("accounts_exported", actor=request.user, request=request, detail=f"{what}, {name}"[:250])
    return response


def _export_book(request, table, period):
    """The A-book or B-book table as a CSV file that Excel opens correctly (UTF-8 with a mark at the start, plain numbers, a total line)."""
    import csv
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponse
    from core.models import MONEY_ROLES, has_role
    from core.parsing import spreadsheet_row
    from . import mt5_books
    if not has_role(request.user, *MONEY_ROLES):
        raise PermissionDenied("Only staff who handle money may download this report.")
    name = f"mt5-{table['side']}-book-{period[0]:%Y-%m-%d}_to_{period[1]:%Y-%m-%d}.csv"
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response.write("\ufeff")
    w = csv.writer(response)
    lines = mt5_books.csv_rows(table, period)
    for line in lines:
        w.writerow(spreadsheet_row(line) if line else [])
    log("accounts_exported", actor=request.user, request=request, detail=f"{table['label']}: {table['accounts']} line(s), {name}"[:250])
    return response


def _export_settlement(request, settlement, period, slip):
    """The settlement table as a CSV file that Excel opens correctly (UTF-8 with a mark at the start, one header row, plain numbers, the total
    line under the accounts). `slip` is ({login: money}, complete): the slippage memo from what the page has already read from the bridge."""
    import csv
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponse
    from core.models import MONEY_ROLES, has_role
    from core.parsing import spreadsheet_row
    if not has_role(request.user, *MONEY_ROLES):
        raise PermissionDenied("Only staff who handle money may download this report.")
    by_login, complete = slip
    name = f"mt5-settlement-{period[0]:%Y-%m-%d}_to_{period[1]:%Y-%m-%d}.csv"
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response.write("\ufeff")
    w = csv.writer(response)
    head = [f"Balance on {period[0]:%d %b %Y}" if h == "Balance at start" else f"Balance on {period[1]:%d %b %Y}" if h == "Balance at end" else h for h in SETTLEMENT_HEAD]
    extra = ["Difference (check)", "Group", "Lots", "Fees (inside commission)", "Credit given", "Credit removed"]
    w.writerow(head + ["Slippage (memo)"] + extra)
    for x in settlement["rows"]:
        slip_cell = round(by_login[str(x["login"])], 2) if str(x["login"]) in by_login else (0 if complete else "")
        w.writerow(spreadsheet_row([x["login"], x["name"], x["book"], *(x[k] for k in ("deposits", "withdrawals", "gross", "swap", "commission", "other", "open", "close", "result", "company", "spread")), slip_cell,
                                    x["diff"], x["group"], x["lots"], x["fees"], x["credit_in"], x["credit_out"]]))
    t = settlement["total"]
    w.writerow(["TOTAL", f"{len(settlement['rows'])} account(s)", "", *(t[k] for k in ("deposits", "withdrawals", "gross", "swap", "commission", "other", "open", "close", "result", "company", "spread")),
                round(sum(by_login.values()), 2) if by_login else (0 if complete else ""), t["diff"], "", t["lots"], t["fees"], t["credit_in"], t["credit_out"]])
    w.writerow([])
    left = settlement.get("left_out") or []
    w.writerow(["Accounts", f"{len(settlement['rows']) + len(left)} on the MT5 server = {len(settlement['rows'])} in the table + {len(left)} left out (listed below)"])
    for x in left:
        w.writerow(spreadsheet_row(["Left out", x["login"], x["name"], x["reason"], x["group"], x["currency"], x["balance"], x["equity"]]))
    for key, value in (("Report", "Settlement by account, from the CRM"), ("Dates", f"{period[0]:%Y-%m-%d} to {period[1]:%Y-%m-%d} (MT5 server days)"),
                       ("Client result", "trade profit + swap + commission (fees included); the company result is the other side of it"),
                       ("Memos", "Spread and slippage are approximate and are in no total: the spread is inside the trade profit."),
                       ("Slippage", "market orders against the price when the TP received the order; " + ("complete" if complete else "NOT complete: open the page and wait until it has read the days, then download again"))):
        w.writerow([key, value])
    log("accounts_exported", actor=request.user, request=request, detail=f"{len(settlement['rows'])} account(s), {name}"[:250])
    return response


def _export_mt5_users(request, rows, usd, totals, period, acct_types, data, with_demo, ab=None):
    """The accounts of the current view (every filter, box and date picked, all pages) as a CSV file for the finance team: login, balance,
    credit and the rest, a total row, and the dates and filters at the bottom. Only roles that handle money may download it."""
    import csv
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponse
    from core.models import MONEY_ROLES, has_role
    from core.parsing import spreadsheet_row
    if not has_role(request.user, *MONEY_ROLES):
        raise PermissionDenied("Only staff who handle money may download this report.")
    day = lambda d: d.strftime("%Y-%m-%d") if d else ""                                        # noqa: E731
    kind_of = lambda r: "Real" if _is_real(r) else ("Demo" if _is_demo(r) else (r["kind"] or "Other").title())    # noqa: E731
    book_of = lambda r: {"A": "A-book", "B": "B-book", "mixed": "Mixed A/B", "": "Book not set" if _is_real(r) else ""}.get(r["book"], r["book"])   # noqa: E731
    head = ["Login", "Name", "CRM client ID", "Country", "MT5 group", "Type", "Book", "Product", "Currency", "Leverage", "Status", "Registered",
            "Last login", "Balance", "Credit", "Equity", "Floating P/L", "Open positions", "Lots"]
    if period:
        head += [f"Balance on {period[0]:%d %b %Y}", "Deposits", "Withdrawals", "Closed P/L (net)", "of which trade profit", "of which swap", "of which commission", "of which fees", "Closed trades",
                 "Other (charges, corrections ...)",
                 f"Balance on {period[1]:%d %b %Y}", "Credit given", "Credit removed", "Client money (deposits - withdrawals + P/L + floating)"]
    if ab:
        head += ["A-book lots", "B-book lots", "A-book %", "B-book %"]
    split_cells = lambda s: [s["a_lots"], s["b_lots"], round(s["a_pct"], 1), round(s["b_pct"], 1)] if s else ["", "", "", ""]    # noqa: E731
    types = [t for t in acct_types if not ("real" in acct_types and t in REAL_BOOK_TYPES)]      # "real" already means all four books
    name = "mt5-accounts-" + ("-".join(types) if types else "all") + (f"-{period[0]:%Y-%m-%d}_to_{period[1]:%Y-%m-%d}" if period else f"-{timezone.localdate():%Y-%m-%d}") + ".csv"
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response.write("﻿")                                    # so Excel reads names in any language correctly
    w = csv.writer(response)
    w.writerow(head)
    for r in rows:
        c = r["client"]
        line = [r["login"], (c.full_name or c.user.username) if c else (r["name"] or ""), c.pk if c else "", (c.country if c else r.get("country")) or "",
                r["group"], kind_of(r), book_of(r), str(r["product"] or ""), r["currency"], f"1:{r['leverage']}" if r["leverage"] else "", r["status"],
                day(r["registration"]), day(r["last_access"]), round(r["balance"] or 0, 2), round(r["credit"] or 0, 2), round(r["equity"] or 0, 2),
                "" if r["profit"] is None else round(r["profit"], 2), r.get("positions") or 0, round(r.get("lots") or 0, 2)]
        if period:
            f, cl = r.get("period") or {}, r.get("close")
            split = [f.get("gross", 0), f.get("swap", 0), f.get("commission", 0), f.get("fees", 0)]
            line += ([cl["open"], f.get("deposits", 0), f.get("withdrawals", 0), f.get("pl", 0), *split, f.get("trades", 0), cl["other"], cl["balance"],
                      f.get("credit_in", 0), f.get("credit_out", 0), r.get("money", "")] if cl else
                     ["opened later", f.get("deposits", 0), f.get("withdrawals", 0), f.get("pl", 0), *split, f.get("trades", 0), "", "", f.get("credit_in", 0),
                      f.get("credit_out", 0), r.get("money", "")])
        if ab:
            line += split_cells(r.get("ab"))
        w.writerow(spreadsheet_row(line))
    total = ["TOTAL", f"{len(usd)} USD account(s)", "", "", "", "", "", "", "USD", "", "", "", "", round(totals["balance"], 2), round(totals["credit"], 2),
             round(totals["equity"], 2), round(totals["profit"], 2), totals["usd_positions"], totals["usd_lots"]]
    if period:
        total += [totals.get("close_open", ""), totals["period_deposits"], totals["period_withdrawals"], totals["period_pl"], totals["period_gross"],
                  totals["period_swap"], totals["period_commission"], totals["period_fees"], int(totals["period_trades"]),
                  totals.get("close_other", ""), totals.get("close_balance", ""), totals["period_credit_in"], totals["period_credit_out"], totals["money"]]
    if ab:
        total += split_cells(None if ab["unknown"] else ab)
    w.writerow(total)
    w.writerow([])
    notes = [("Report", "All MT5 accounts, from the CRM"), ("Created", timezone.now().strftime("%Y-%m-%d %H:%M UTC")),
             ("Balances read from MT5 at", data["at"].strftime("%Y-%m-%d %H:%M:%S UTC") if data.get("at") else ""),
             ("Accounts shown", len(rows)), ("Account types", ", ".join(types) or "all"), ("Ticked accounts", _pick_note(request)),
             ("Dates", f"{period[0]:%Y-%m-%d} to {period[1]:%Y-%m-%d} (MT5 server days)" if period else "none picked"),
             ("Totals", "USD accounts only; demo accounts are left out unless Demo was ticked; other currencies are not added.")]
    if ab:
        notes.append(("A-book / B-book", f"lots of buy and sell deals {ab['start']:%Y-%m-%d} to {ab['end']:%Y-%m-%d}; A-book and B-book accounts follow Group mapping; mixed ones count as A-book where MT5 recorded the liquidity provider's price"))
    for key, value in notes:
        w.writerow([key, value])
    log("accounts_exported", actor=request.user, request=request, detail=f"{len(rows)} account(s), {name}, filters: {request.GET.urlencode()}"[:250])
    return response


def _pick_note(request) -> str:
    """One line for the CSV: whether ticked accounts narrowed it."""
    picked, mode = _picked_logins(request.GET.get("pick")), request.GET.get("pickmode")
    if not picked or mode not in ("only", "hide"):
        return "not used"
    return f"only the {len(picked)} ticked" if mode == "only" else f"the {len(picked)} ticked left out"


def _box_link(request, name: str) -> str:
    """The address that ticks (or, when already ticked, clears) one box, keeping every other choice."""
    other = _without(request.GET, name, "page")
    if request.GET.get(name) == "1":
        return other
    return (other + "&" if other else "") + f"{name}=1"


def _deposit_link(request, period) -> str:
    """Like _box_link, and when no dates are picked it picks the last 30 days, since deposits are read for a period."""
    if period or request.GET.get("deposit") == "1":
        return _box_link(request, "deposit")
    from datetime import timedelta
    end = timezone.localdate()
    base = _without(request.GET, "deposit", "page", "from", "to")
    return (base + "&" if base else "") + f"from={end - timedelta(days=29)}&to={end}&deposit=1"


def _is_real(r) -> bool:
    if r["kind"]:
        return r["kind"] == "live"
    return r["group"].lower().startswith("real")


def _is_demo(r) -> bool:
    if r["kind"]:
        return r["kind"] == "demo"
    return r["group"].lower().startswith("demo")


# the quick buttons above the list: real or demo from the group's kind (or its name when the kind is not set), the book
# from Group mapping
REAL_BOOK_TYPES = ("real_a", "real_b", "real_mixed", "real_unset")
ACCOUNT_TYPES = {
    "real": ("Real", _is_real),
    "real_a": ("Real, A-book", lambda r: _is_real(r) and r["book"] == "A"),
    "real_b": ("Real, B-book", lambda r: _is_real(r) and r["book"] == "B"),
    "real_mixed": ("Real, mixed A/B", lambda r: _is_real(r) and r["book"] == "mixed"),
    "real_unset": ("Real, book not set", lambda r: _is_real(r) and not r["book"]),
    "demo": ("Demo", _is_demo),
}


def _period_from(request):
    """(start, end) dates from ?from= and ?to= (either may be left empty), or None when neither is given."""
    from datetime import date, timedelta
    from mt5.period import MAX_DAYS

    def day(text):
        try:
            return date.fromisoformat((text or "").strip())
        except ValueError:
            return None
    start, end = day(request.GET.get("from")), day(request.GET.get("to"))
    if not start and not end:
        return None
    end = end or timezone.localdate()
    start = start or end - timedelta(days=29)
    if start > end:
        start, end = end, start
    if (end - start).days >= MAX_DAYS:
        start = end - timedelta(days=MAX_DAYS - 1)
    return start, end


@money_role_required
def wallets(request):
    from django.db.models import Sum
    from .models import Wallet, WalletEntry
    return render(request, "staff/wallets.html", {
        "wallets": Wallet.objects.exclude(balance=0).select_related("client__user").order_by("-balance"),
        "total": Wallet.objects.aggregate(s=Sum("balance"))["s"] or 0,
        "entries": WalletEntry.objects.select_related("client__user", "transaction")[:200],
    })
