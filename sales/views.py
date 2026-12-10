"""Leads list and kanban, lead detail, conversion, CSV import, web-form API, tasks, activities, pipeline settings."""

from core.parsing import safe_next
from core.parsing import safe_int
import json

from django.contrib import messages
from django.db.models import Count, Q
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from clients.decorators import staff_required
from clients.models import Client, log
from core.decorators import role_required
from core.models import ROLE_OWNER, Setting

from .forms import (ActivityForm, AssignmentFormSet, ImportForm, LeadFilterForm, LeadForm, ScoringFormSet, StageFormSet, TaskForm,
                    TemplateFormSet)
from .models import Activity, Lead, MessageTemplate, Stage, Task
from .services import LeadRuleError, convert_lead, create_lead, import_csv, move_stage, rescore, timeline


def _filtered(request):
    form = LeadFilterForm(request.GET or None)
    qs = Lead.objects.select_related("stage", "owner", "client__user")
    if form.is_valid():
        d = form.cleaned_data
        if d.get("q"):
            q = d["q"]
            qs = qs.filter(Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(email__icontains=q) | Q(phone__icontains=q))
        if d.get("stage"):
            qs = qs.filter(stage=d["stage"])
        if d.get("owner"):
            qs = qs.filter(owner=d["owner"])
        if d.get("source"):
            qs = qs.filter(source__icontains=d["source"])
        if d.get("mine"):
            qs = qs.filter(owner=request.user)
    return form, qs


@staff_required
def leads(request):
    form, qs = _filtered(request)
    return render(request, "sales/leads.html", {"form": form, "leads": qs[:300], "total": qs.count()})


@staff_required
def kanban(request):
    form, qs = _filtered(request)
    stages = list(Stage.objects.filter(active=True))
    by_stage = {s.pk: [] for s in stages}
    for lead in qs[:600]:
        by_stage.setdefault(lead.stage_id, []).append(lead)
    return render(request, "sales/kanban.html", {"form": form, "columns": [(s, by_stage.get(s.pk, [])) for s in stages], "stages": stages})


@staff_required
def lead_new(request):
    form = LeadForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = {k: v for k, v in form.cleaned_data.items()}
        data["owner_id"] = data.pop("owner").pk if data.get("owner") else None
        data["stage_id"] = data.pop("stage").pk if data.get("stage") else None
        lead, dup = create_lead(data, actor=request.user, source=data.get("source") or "manual", request=request)
        if dup:
            messages.warning(request, f"Saved, but this looks like a duplicate of lead #{dup.pk} ({dup}).")
        else:
            messages.success(request, "Lead created.")
        return redirect("lead_detail", pk=lead.pk)
    return render(request, "sales/lead_form.html", {"form": form})


@staff_required
def lead_detail(request, pk):
    lead = get_object_or_404(Lead.objects.select_related("stage", "owner", "client__user", "duplicate_of"), pk=pk)
    form = LeadForm(instance=lead)
    activity_form = ActivityForm(initial={"type": "call", "direction": "out"})
    task_form = TaskForm(initial={"assigned_to": request.user, "due_at": timezone.now() + timezone.timedelta(days=1)})
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "save":
            form = LeadForm(request.POST, instance=lead)
            if form.is_valid():
                form.save()
                rescore(lead)
                messages.success(request, "Lead saved.")
                return redirect("lead_detail", pk=pk)
        elif action == "activity":
            activity_form = ActivityForm(request.POST)
            if activity_form.is_valid():
                a = activity_form.save(commit=False)
                a.lead, a.client, a.created_by = lead, lead.client, request.user
                a.save()
                lead.last_contact_at = timezone.now()
                lead.save(update_fields=["last_contact_at"])
                messages.success(request, f"{a.get_type_display()} logged.")
                return redirect("lead_detail", pk=pk)
        elif action == "task":
            task_form = TaskForm(request.POST)
            if task_form.is_valid():
                t = task_form.save(commit=False)
                t.lead, t.client, t.created_by = lead, lead.client, request.user
                t.save()
                messages.success(request, "Task added.")
                return redirect("lead_detail", pk=pk)
        elif action == "move":
            stage = get_object_or_404(Stage, pk=safe_int(request.POST.get("stage"), 0))
            try:
                move_stage(lead, stage, actor=request.user, request=request)
                messages.success(request, f"Moved to {stage}.")
            except LeadRuleError as exc:
                messages.error(request, str(exc))
            return redirect("lead_detail", pk=pk)
        elif action == "convert":
            try:
                client = convert_lead(lead, actor=request.user, request=request)
                messages.success(request, f"{lead} is now client #{client.pk}. They can log in after a password reset.")
                return redirect("staff_client_detail", pk=client.pk)
            except LeadRuleError as exc:
                messages.error(request, str(exc))
    templates = MessageTemplate.objects.filter(active=True)
    rendered = []
    company = Setting.get("company_name")
    for t in templates:
        subj, body = t.render(lead, agent=request.user, company=company)
        rendered.append({"t": t, "subject": subj, "body": body})
    return render(request, "sales/lead_detail.html", {
        "lead": lead, "form": form, "activity_form": activity_form, "task_form": task_form, "stages": Stage.objects.filter(active=True),
        "timeline": timeline(lead=lead, client=lead.client), "tasks": lead.tasks.filter(done=False), "templates": rendered,
        "phone_digits": Lead.normalise_phone(lead.phone),
    })


@staff_required
@require_POST
def lead_move(request, pk):
    lead = get_object_or_404(Lead, pk=pk)
    stage = get_object_or_404(Stage, pk=safe_int(request.POST.get("stage"), 0))
    try:
        move_stage(lead, stage, actor=request.user, request=request)
    except LeadRuleError as exc:
        messages.error(request, str(exc))
    return redirect(safe_next(request, "kanban"))


@staff_required
def lead_import(request):
    form = ImportForm(request.POST or None, request.FILES or None)
    result = None
    if request.method == "POST" and form.is_valid():
        raw = form.cleaned_data["file"].read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        try:
            result = import_csv(text, actor=request.user, request=request)
            messages.success(request, f"Imported {result['created']} lead(s); {result['duplicates']} flagged as possible duplicates; {result['skipped']} empty rows skipped.")
        except LeadRuleError as exc:
            messages.error(request, str(exc))
    return render(request, "sales/lead_import.html", {"form": form, "result": result})


@csrf_exempt
def lead_capture_api(request):
    """POST /api/leads/ with JSON or form fields and header X-API-Key. Web forms and Zapier use this."""
    if request.method != "POST":
        return JsonResponse({"error": "POST only"}, status=405)
    import hmac
    from core import lockout
    key = Setting.get("lead_api_key")
    address = lockout.address_of(request)
    if lockout.count("leadky", address=address) >= 20:                 # stop guessing the key
        return JsonResponse({"error": "too many wrong keys, try later"}, status=429)
    if len(key) < 24 or not hmac.compare_digest(request.headers.get("X-API-Key", "").encode(), key.encode()):
        lockout.record("leadky", "lead-api", address[:45])
        return JsonResponse({"error": "invalid API key"}, status=403)
    if request.content_type and "json" in request.content_type:
        try:
            payload = json.loads(request.body or b"{}")
        except ValueError:
            return HttpResponseBadRequest("bad json")
    else:
        payload = request.POST.dict()
    if not isinstance(payload, dict):
        return HttpResponseBadRequest("send one lead as an object")
    allowed = {"first_name", "last_name", "email", "phone", "country", "language", "source", "utm_source", "utm_medium",
               "utm_campaign", "landing_page", "tags", "notes", "preferred_channel"}
    data = {k: str(v)[:250] for k, v in payload.items() if k in allowed}
    if not (data.get("email") or data.get("phone")):
        return JsonResponse({"error": "email or phone required"}, status=400)
    data["first_name"] = data.get("first_name") or (data.get("email") or data.get("phone")).split("@")[0]
    for flag in ("consent_email", "consent_whatsapp", "consent_call"):
        if str(payload.get(flag, "")).lower() in ("1", "true", "yes", "on"):
            data[flag] = True
    lead, dup = create_lead(data, source=data.get("source") or "web form")
    return JsonResponse({"id": lead.pk, "duplicate_of": dup.pk if dup else None, "owner": lead.owner.username if lead.owner else None}, status=201)


@staff_required
def tasks(request):
    scope = request.GET.get("scope", "mine")
    qs = Task.objects.select_related("lead", "client__user", "assigned_to")
    if scope == "mine":
        qs = qs.filter(assigned_to=request.user)
    open_tasks = qs.filter(done=False)
    now = timezone.now()
    return render(request, "sales/tasks.html", {
        "scope": scope,
        "overdue": [t for t in open_tasks if t.due_at < now],
        "today": [t for t in open_tasks if now <= t.due_at < now.replace(hour=23, minute=59, second=59)],
        "later": [t for t in open_tasks if t.due_at >= now.replace(hour=23, minute=59, second=59)],
        "done": qs.filter(done=True)[:30],
    })


@staff_required
@require_POST
def task_done(request, pk):
    t = get_object_or_404(Task, pk=pk)
    t.done, t.done_at = not t.done, timezone.now() if not t.done else None
    t.save(update_fields=["done", "done_at"])
    return redirect(safe_next(request, "tasks"))


@staff_required
@require_POST
def client_activity(request, pk):
    """Log an activity or task straight from the client 360 page."""
    client = get_object_or_404(Client, pk=pk)
    lead = getattr(client, "lead", None)
    if request.POST.get("action") == "task":
        f = TaskForm(request.POST)
        if f.is_valid():
            t = f.save(commit=False)
            t.client, t.lead, t.created_by = client, lead, request.user
            t.save()
            messages.success(request, "Task added.")
        else:
            messages.error(request, f"Task not saved: {f.errors.as_text()}")
    else:
        f = ActivityForm(request.POST)
        if f.is_valid():
            a = f.save(commit=False)
            a.client, a.lead, a.created_by = client, lead, request.user
            a.save()
            if lead:
                lead.last_contact_at = timezone.now()
                lead.save(update_fields=["last_contact_at"])
            messages.success(request, f"{a.get_type_display()} logged.")
        else:
            messages.error(request, f"Not saved: {f.errors.as_text()}")
    return redirect("staff_client_detail", pk=pk)


def _formset_page(request, formset_cls, qs, template, title, help_text):
    if request.method == "POST":
        fs = formset_cls(request.POST, queryset=qs)
        if fs.is_valid():
            fs.save()
            messages.success(request, "Saved.")
            return redirect(request.path)
    else:
        fs = formset_cls(queryset=qs)
    return render(request, template, {"formset": fs, "title": title, "help_text": help_text})


@role_required(ROLE_OWNER)
def pipeline_settings(request):
    Stage.seed()
    return _formset_page(request, StageFormSet, Stage.objects.all(), "sales/formset.html", "Pipeline stages",
                         "Order decides the kanban columns. 'Requires deposit' blocks the stage until the client has a completed deposit (PRD 6.2).")


@role_required(ROLE_OWNER)
def templates_settings(request):
    return _formset_page(request, TemplateFormSet, MessageTemplate.objects.all(), "sales/formset.html", "Email and WhatsApp templates",
                         "Placeholders: {first_name} {last_name} {company} {agent}. WhatsApp Business templates need Meta approval before sending at scale.")


@role_required(ROLE_OWNER)
def scoring_settings(request):
    return _formset_page(request, ScoringFormSet, __import__("sales.models", fromlist=["ScoringRule"]).ScoringRule.objects.all(),
                         "sales/formset.html", "Lead scoring rules", "Points add up per matching rule. Leads are scored on creation and on save.")


@role_required(ROLE_OWNER)
def assignment_settings(request):
    return _formset_page(request, AssignmentFormSet, __import__("sales.models", fromlist=["AssignmentRule"]).AssignmentRule.objects.all(),
                         "sales/formset.html", "Lead auto-assignment", "New leads go to the matching rule (country/language) with the oldest last assignment, so matches rotate round-robin. A rule with empty country and language catches everything else.")
