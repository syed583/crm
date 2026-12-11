"""Lead rules: duplicates, auto-assignment, scoring, stage rules, conversion, CSV import, timeline."""

from __future__ import annotations

import csv
import io
from itertools import chain

from django.contrib.auth import get_user_model
from django.utils import timezone

from clients.models import AuditLog, Client, Transaction, log

from .models import Activity, AssignmentRule, Lead, ScoringRule, Stage, Task


class LeadRuleError(Exception):
    pass


def first_stage() -> Stage:
    Stage.seed()
    return Stage.objects.filter(active=True).order_by("sort_order").first()


def create_lead(data: dict, *, actor=None, source: str = "", request=None) -> tuple[Lead, Lead | None]:
    """Create a lead with duplicate detection, auto-assignment and scoring. Returns (lead, duplicate_or_None)."""
    lead = Lead(**{k: v for k, v in data.items() if k in {f.name for f in Lead._meta.fields}})
    lead.source = lead.source or source
    if not lead.stage_id:
        lead.stage = first_stage()
    dup = lead.find_duplicate()
    if dup:
        lead.duplicate_of = dup
        lead.owner = dup.owner
    if lead.owner_id is None and not dup:
        lead.owner = AssignmentRule.pick(lead)
    lead.score = ScoringRule.score(lead)
    lead.save()
    Activity.objects.create(type=Activity.Type.SYSTEM, lead=lead, subject="Lead created",
                            body=f"Source: {lead.source or 'unknown'}" + (f". Possible duplicate of lead #{dup.pk}" if dup else ""),
                            created_by=actor)
    log("lead_created", actor=actor, request=request, detail=f"lead #{lead.pk} {lead} via {lead.source}")
    return lead, dup


def rescore(lead: Lead) -> None:
    lead.score = ScoringRule.score(lead)
    lead.save(update_fields=["score"])


def move_stage(lead: Lead, stage: Stage, *, actor, request=None) -> None:
    if stage.requires_deposit:
        has_deposit = bool(lead.client_id) and Transaction.objects.filter(
            client=lead.client, type=Transaction.Type.DEPOSIT, status=Transaction.Status.COMPLETED).exists()
        if not has_deposit:
            raise LeadRuleError(f"'{stage.name}' needs a converted client with a completed deposit first.")
    old = lead.stage
    lead.stage, lead.stage_changed_at = stage, timezone.now()
    lead.save(update_fields=["stage", "stage_changed_at"])
    Activity.objects.create(type=Activity.Type.SYSTEM, lead=lead, client=lead.client, subject=f"Stage: {old} -> {stage}", created_by=actor)
    log("lead_stage_changed", actor=actor, client=lead.client, request=request, detail=f"lead #{lead.pk}: {old} -> {stage}")


def convert_lead(lead: Lead, *, actor, request=None) -> Client:
    """Create the client login for a lead (or link to an existing client with the same email)."""
    if lead.client_id:
        return lead.client
    User = get_user_model()
    client = None
    if lead.email:
        client = Client.objects.filter(user__email__iexact=lead.email).first()
    if client is None:
        if not lead.email:
            raise LeadRuleError("A lead needs an email address before it can become a client.")
        base = (lead.email.split("@")[0] or "client").lower()[:20]
        username, n = base, 1
        while User.objects.filter(username=username).exists():
            n += 1
            username = f"{base}{n}"
        import secrets
        user = User.objects.create_user(username=username, email=lead.email.lower(), password=secrets.token_urlsafe(16),
                                        first_name=lead.first_name, last_name=lead.last_name)
        client = Client.objects.create(user=user, phone=lead.phone, country=lead.country or "-", language=lead.language,
                                       timezone=lead.timezone, preferred_channel=lead.preferred_channel, owner=lead.owner,
                                       consent_call=lead.consent_call, consent_email=lead.consent_email, consent_whatsapp=lead.consent_whatsapp)
    lead.client = client
    lead.save(update_fields=["client"])
    Activity.objects.filter(lead=lead, client__isnull=True).update(client=client)
    Task.objects.filter(lead=lead, client__isnull=True).update(client=client)
    Activity.objects.create(type=Activity.Type.SYSTEM, lead=lead, client=client, subject="Converted to client", created_by=actor)
    log("lead_converted", actor=actor, client=client, request=request, detail=f"lead #{lead.pk}")
    return client


def sync_stage_from_client(client: Client) -> None:
    """Stage rules driven by facts: KYC pending -> 'KYC pending'; KYC approved -> 'Verified'; first completed deposit -> 'Funded'."""
    lead = getattr(client, "lead", None)
    if lead is None:
        return
    Stage.ensure_verified()
    stages = {s.name: s for s in Stage.objects.all()}
    if client.kyc_status == Client.KYC.PENDING and "KYC pending" in stages and lead.stage.sort_order < stages["KYC pending"].sort_order:
        lead.stage, lead.stage_changed_at = stages["KYC pending"], timezone.now()
        lead.save(update_fields=["stage", "stage_changed_at"])
    if client.kyc_status == Client.KYC.APPROVED and "Verified" in stages and lead.stage.sort_order < stages["Verified"].sort_order:
        lead.stage, lead.stage_changed_at = stages["Verified"], timezone.now()
        lead.save(update_fields=["stage", "stage_changed_at"])
    funded = Transaction.objects.filter(client=client, type=Transaction.Type.DEPOSIT, status=Transaction.Status.COMPLETED).exists()
    if funded and "Funded" in stages and lead.stage.sort_order < stages["Funded"].sort_order:
        lead.stage, lead.stage_changed_at = stages["Funded"], timezone.now()
        lead.save(update_fields=["stage", "stage_changed_at"])


IMPORT_COLUMNS = ["first_name", "last_name", "email", "phone", "country", "language", "source", "utm_source", "utm_medium",
                  "utm_campaign", "tags", "notes"]


def import_csv(text: str, *, actor, request=None) -> dict:
    """Import leads from CSV text. Header names are matched case-insensitively to IMPORT_COLUMNS."""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise LeadRuleError("The file has no header row.")
    header = {h.strip().lower().replace(" ", "_"): h for h in reader.fieldnames}
    if "first_name" not in header and "name" not in header and "email" not in header:
        raise LeadRuleError("Need at least a first_name, name or email column.")
    created = dups = skipped = 0
    for row in reader:
        data = {col: (row.get(header[col]) or "").strip() for col in IMPORT_COLUMNS if col in header}
        if "name" in header and not data.get("first_name"):
            parts = (row.get(header["name"]) or "").strip().split(" ", 1)
            data["first_name"] = parts[0]
            data["last_name"] = parts[1] if len(parts) > 1 else data.get("last_name", "")
        if not (data.get("first_name") or data.get("email") or data.get("phone")):
            skipped += 1
            continue
        data["first_name"] = data.get("first_name") or (data.get("email") or data.get("phone")).split("@")[0]
        _, dup = create_lead(data, actor=actor, source=data.get("source") or "csv import", request=None)
        created += 1
        dups += 1 if dup else 0
    log("leads_imported", actor=actor, request=request, detail=f"{created} created, {dups} flagged duplicate, {skipped} skipped")
    return {"created": created, "duplicates": dups, "skipped": skipped}


def timeline(*, lead: Lead | None = None, client: Client | None = None, limit: int = 200) -> list[dict]:
    """Merged, newest-first history: activities, tasks, transactions, audit entries."""
    items: list[dict] = []
    acts = Activity.objects.none()
    if client is not None:
        acts = Activity.objects.filter(client=client)
        if lead is None:
            lead = getattr(client, "lead", None)
    if lead is not None:
        acts = acts | Activity.objects.filter(lead=lead)
    for a in acts.select_related("created_by").distinct()[:limit]:
        items.append({"at": a.created_at, "kind": a.type, "title": a.subject or a.get_type_display(), "body": a.body,
                      "who": a.created_by, "extra": " ".join(x for x in [a.get_direction_display() if a.direction else "", a.outcome,
                                                                      f"{a.duration_sec // 60}m{a.duration_sec % 60:02d}s" if a.duration_sec else ""] if x)})
    tasks = Task.objects.none()
    if client is not None:
        tasks = tasks | Task.objects.filter(client=client)
    if lead is not None:
        tasks = tasks | Task.objects.filter(lead=lead)
    for t in tasks.distinct()[:limit]:
        items.append({"at": t.done_at or t.due_at, "kind": "task", "title": ("Done: " if t.done else "Task due: ") + t.title,
                      "body": "", "who": t.assigned_to, "extra": ""})
    if client is not None:
        for tx in Transaction.objects.filter(client=client).select_related("account")[:limit]:
            items.append({"at": tx.requested_at, "kind": "money", "title": f"{tx.get_type_display()} {tx.signed_amount:.2f} {tx.currency} on {tx.account.login}",
                          "body": tx.staff_note or tx.client_note, "who": tx.requested_by, "extra": tx.get_status_display()})
        for e in AuditLog.objects.filter(client=client).exclude(action="client_login").select_related("actor")[:limit]:
            items.append({"at": e.at, "kind": "audit", "title": e.action.replace("_", " "), "body": e.detail, "who": e.actor, "extra": ""})
    items.sort(key=lambda x: x["at"] or timezone.now(), reverse=True)
    return items[:limit]


def expiring_documents(days: int):
    from clients.models import KYCDocument
    today = timezone.now().date()
    return KYCDocument.objects.filter(expires_on__isnull=False, expires_on__lte=today + timezone.timedelta(days=days)).select_related("client__user").order_by("expires_on")
