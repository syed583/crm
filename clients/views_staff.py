"""Staff pages: client list, client detail with KYC review and account opening, KYC queue, document download."""

from django.contrib import messages
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from mt5.manager_service import ManagerServiceError, using_fake_backend

from .decorators import staff_required
from .forms import ClientFilterForm, DocumentReviewForm, KYCReviewForm, OpenAccountForm
from .models import AuditLog, Client, KYCDocument, TradingAccount, log
from .services import AccountRuleError, open_account, refresh_account, reset_password, review_kyc

STAFF_ONE_TIME_KEY = "staff_one_time_credentials"


@staff_required
def client_list(request):
    form = ClientFilterForm(request.GET or None)
    qs = Client.objects.select_related("user").prefetch_related("accounts")
    if form.is_valid():
        q = form.cleaned_data.get("q")
        kyc = form.cleaned_data.get("kyc")
        if q:
            cond = (Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q) |
                    Q(user__email__icontains=q) | Q(user__username__icontains=q))
            if q.isdigit():
                cond |= Q(accounts__login=int(q))
            qs = qs.filter(cond).distinct()
        if kyc:
            qs = qs.filter(kyc_status=kyc)
    return render(request, "staff/clients.html", {
        "form": form, "clients": qs[:200], "total": qs.count(),
        "pending": Client.objects.filter(kyc_status=Client.KYC.PENDING).count(),
    })


@staff_required
def kyc_queue(request):
    clients = Client.objects.filter(kyc_status=Client.KYC.PENDING).select_related("user").order_by("kyc_submitted_at")
    return render(request, "staff/kyc_queue.html", {"clients": clients})


@staff_required
def client_detail(request, pk):
    client = get_object_or_404(Client.objects.select_related("user"), pk=pk)
    review_form = KYCReviewForm(prefix="kyc")
    live_form = OpenAccountForm(kind=TradingAccount.Kind.LIVE, prefix="live")
    demo_form = OpenAccountForm(kind=TradingAccount.Kind.DEMO, prefix="demo")

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "review_kyc":
            review_form = KYCReviewForm(request.POST, prefix="kyc")
            if review_form.is_valid():
                approve = review_form.cleaned_data["decision"] == "approve"
                review_kyc(client, approve=approve, reviewer=request.user,
                           reason=review_form.cleaned_data.get("reason", ""), request=request)
                messages.success(request, "KYC approved." if approve else "KYC rejected.")
                return redirect("staff_client_detail", pk=pk)
        elif action == "review_document":
            doc = get_object_or_404(KYCDocument, pk=request.POST.get("doc_id"), client=client)
            f = DocumentReviewForm(request.POST)
            if f.is_valid():
                doc.status = f.cleaned_data["status"]
                doc.review_note = f.cleaned_data["review_note"]
                doc.save(update_fields=["status", "review_note"])
                log("kyc_document_reviewed", actor=request.user, client=client, request=request,
                    detail=f"{doc.get_doc_type_display()}: {doc.status}")
                messages.success(request, "Document updated.")
                return redirect("staff_client_detail", pk=pk)
        elif action in ("open_live", "open_demo"):
            kind = TradingAccount.Kind.LIVE if action == "open_live" else TradingAccount.Kind.DEMO
            form = OpenAccountForm(request.POST, kind=kind, prefix=kind)
            if form.is_valid():
                try:
                    account, created = open_account(client, form.cleaned_data["mapping"], form.cleaned_data["leverage"],
                                                    kind, actor=request.user, request=request)
                except (AccountRuleError, ManagerServiceError) as exc:
                    messages.error(request, f"Account not opened: {exc}")
                else:
                    request.session[STAFF_ONE_TIME_KEY] = {"account_id": account.pk, "login": created.login,
                                                           "master": created.master_password,
                                                           "investor": created.investor_password}
                    messages.success(request, f"Account {created.login} opened.")
                    return redirect("staff_client_detail", pk=pk)
            if kind == TradingAccount.Kind.LIVE:
                live_form = form
            else:
                demo_form = form
        elif action == "reset_password":
            account = get_object_or_404(TradingAccount, pk=request.POST.get("account_id"), client=client)
            try:
                new = reset_password(account, actor=request.user, request=request,
                                     investor=request.POST.get("which") == "investor")
            except ManagerServiceError as exc:
                messages.error(request, f"Password reset failed: {exc}")
            else:
                request.session[STAFF_ONE_TIME_KEY] = {"account_id": account.pk, "login": account.login,
                                                       "master": None if request.POST.get("which") == "investor" else new,
                                                       "investor": new if request.POST.get("which") == "investor" else None}
                return redirect("staff_client_detail", pk=pk)
        elif action == "refresh":
            account = get_object_or_404(TradingAccount, pk=request.POST.get("account_id"), client=client)
            try:
                refresh_account(account)
                messages.success(request, f"Balance for {account.login} refreshed.")
            except ManagerServiceError as exc:
                messages.error(request, f"Could not read the account: {exc}")
            return redirect("staff_client_detail", pk=pk)

    creds = request.session.pop(STAFF_ONE_TIME_KEY, None)
    if creds:
        log("credentials_shown", actor=request.user, client=client,
            account=TradingAccount.objects.filter(pk=creds.get("account_id")).first(), request=request,
            detail="shown to staff once")
    return render(request, "staff/client_detail.html", {
        "client": client,
        "documents": client.documents.all(),
        "accounts": client.accounts.select_related("group", "product"),
        "audit": AuditLog.objects.filter(client=client).select_related("actor")[:30],
        "review_form": review_form, "live_form": live_form, "demo_form": demo_form,
        "doc_statuses": KYCDocument.Status.choices,
        "creds": creds,
        "fake_backend": using_fake_backend(),
    })


@staff_required
def document_download(request, pk):
    doc = get_object_or_404(KYCDocument, pk=pk)
    log("kyc_document_viewed", actor=request.user, client=doc.client, request=request, detail=doc.get_doc_type_display())
    try:
        return FileResponse(doc.file.open("rb"), as_attachment=False, filename=doc.original_name or doc.file.name)
    except FileNotFoundError:
        raise Http404("File missing on disk")
