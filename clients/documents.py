"""Documents the team keeps for a client (or for every client), and which of them the client may see."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from core.access import allowed, refusal
from core.parsing import safe_int
from core.uploads import check_upload, remove_file, serve_upload

from .decorators import client_required, staff_required
from .models import Client, ClientFile, log


def _save(request, client: Client | None) -> None:
    title, upload = request.POST.get("title", "").strip()[:160], request.FILES.get("file")
    if not title or upload is None:
        messages.error(request, "Give the document a title and choose a file.")
        return
    try:
        upload = check_upload(upload)
    except forms.ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return
    kind = request.POST.get("kind") if request.POST.get("kind") in ClientFile.Kind.values else ClientFile.Kind.OTHER
    doc = ClientFile.objects.create(client=client, title=title, kind=kind, file=upload, original_name=upload.name[:255],
                                    visible_to_client=client is None or request.POST.get("visible") == "on", uploaded_by=request.user)
    log("document_added", actor=request.user, client=client, request=request, detail=f"{doc.title} ({'client can see' if doc.visible_to_client else 'team only'})")
    messages.success(request, "Document saved.")


def _manage(request, client: Client | None):
    """The staff page for one client's documents, or the ones every client sees."""
    if not allowed(request.user, "documents"):
        messages.error(request, refusal("documents"))
        return redirect("staff_client_detail", pk=client.pk) if client else redirect("dashboard")
    if request.method == "POST":
        if request.POST.get("action") in ("remove", "share"):
            doc = ClientFile.objects.filter(pk=safe_int(request.POST.get("file_id"), 0), client=client).first()
            if doc and request.POST["action"] == "remove":
                log("document_removed", actor=request.user, client=client, request=request, detail=doc.title)
                stored = doc.file.name
                doc.delete()
                remove_file(doc.file.storage, stored)
            elif doc and client is not None:
                doc.visible_to_client = not doc.visible_to_client
                doc.save(update_fields=["visible_to_client"])
                log("document_sharing_changed", actor=request.user, client=client, request=request, detail=f"{doc.title}: {doc.visible_to_client}")
        else:
            _save(request, client)
        return redirect(request.path)
    return render(request, "staff/documents.html", {"client": client, "files": ClientFile.objects.filter(client=client).select_related("uploaded_by"),
                                                    "kinds": ClientFile.Kind.choices})


@staff_required
def client_files(request, pk):
    return _manage(request, get_object_or_404(Client.objects.select_related("user"), pk=pk))


@staff_required
def company_files(request):
    return _manage(request, None)


@client_required
def my_documents(request):
    from django.db.models import Q
    files = ClientFile.objects.filter(Q(client=request.client) | Q(client__isnull=True), visible_to_client=True)
    return render(request, "clients/documents.html", {"files": files, "identity": request.client.documents.all()})


def download(request, pk):
    if not request.user.is_authenticated:
        raise Http404
    doc = get_object_or_404(ClientFile, pk=pk)
    if request.user.is_staff:
        if not allowed(request.user, "documents"):
            raise PermissionDenied(refusal("documents"))
    else:
        client = getattr(request.user, "client", None)
        if client is None or not doc.visible_to_client or doc.client_id not in (None, client.pk):
            raise Http404
    log("document_opened", actor=request.user, client=doc.client, request=request, detail=doc.title)
    return serve_upload(doc.file, doc.original_name or doc.file.name)
