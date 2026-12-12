"""Tickets and live chat: client side and staff side share the thread; staff can add internal notes."""

import logging

from django.contrib import messages
from django.core.mail import send_mail
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.parsing import spreadsheet_row, safe_int
from clients.decorators import client_required, staff_required
from clients.models import log
from core.models import Setting

from .models import Ticket, TicketMessage


def _post_message(ticket: Ticket, author, body: str, internal: bool = False, request=None) -> TicketMessage:
    msg = TicketMessage.objects.create(ticket=ticket, author=author, body=body.strip()[:5000], internal=internal)
    now = timezone.now()
    if author and author.is_staff:
        if not internal:
            ticket.last_staff_message_at = now
            if ticket.status == Ticket.Status.OPEN:
                ticket.status = Ticket.Status.PENDING
            # email the client a copy (console backend in development)
            to = ticket.client.email
            if to:
                try:
                    sent = send_mail(f"[{Setting.get('company_name')}] {ticket.ref}: {ticket.subject}", msg.body, None, [to], fail_silently=False)
                except Exception as exc:                      # the reply stays on the ticket; the failure and its reason are logged
                    sent = 0
                    logging.getLogger("crm.mail").warning("Ticket %s: reply not emailed (%s: %s)", ticket.ref, type(exc).__name__, str(exc)[:200])
                if sent:                                      # "emailed" only when the mail server took it (0 = dropped, no mail service set up)
                    msg.emailed = True
                    msg.save(update_fields=["emailed"])
    else:
        ticket.last_client_message_at = now
        ticket.status = Ticket.Status.OPEN
    ticket.save()
    return msg


# ---------------------------------------------------------------- client

@client_required
def client_tickets(request):
    tickets = request.client.tickets.all()
    if request.method == "POST":
        subject = request.POST.get("subject", "").strip()
        body = request.POST.get("body", "").strip()
        channel = request.POST.get("channel", Ticket.Channel.TICKET)
        if not subject or not body:
            messages.error(request, "Give the ticket a subject and a message.")
        else:
            category = request.POST.get("category") if request.POST.get("category") in Ticket.Category.values else Ticket.Category.QUESTION
            t = Ticket.objects.create(client=request.client, subject=subject[:160], category=category, priority=Ticket.priority_for(category),
                                      channel=channel if channel in Ticket.Channel.values else Ticket.Channel.TICKET)
            _post_message(t, request.user, body, request=request)
            log("complaint_opened" if category == Ticket.Category.COMPLAINT else "ticket_opened", actor=request.user, client=request.client,
                request=request, detail=f"{t.ref} {t.subject}")
            messages.success(request, f"Your ticket {t.ref} is open. Quote this number if you contact us about it.")
            return redirect("client_ticket", pk=t.pk)
    return render(request, "support/client_tickets.html", {"tickets": tickets, "support_email": Setting.get("support_email"), "support_phone": Setting.get("support_phone"), "categories": Ticket.Category.choices})


@client_required
def client_ticket(request, pk):
    ticket = get_object_or_404(Ticket, pk=pk, client=request.client)
    if request.method == "POST":
        body = request.POST.get("body", "").strip()
        if body:
            _post_message(ticket, request.user, body, request=request)
        return redirect("client_ticket", pk=pk)
    return render(request, "support/thread.html", {"ticket": ticket, "msgs": ticket.messages.filter(internal=False), "staff_view": False,
                                                   "poll_url": f"/support/tickets/{pk}/messages.json"})


def _messages_json(request, ticket, staff_view: bool):
    since = safe_int(request.GET.get("since"), 0, 0)
    qs = ticket.messages.all() if staff_view else ticket.messages.filter(internal=False)
    if since:
        qs = qs.filter(pk__gt=since)
    return JsonResponse({"status": ticket.status, "messages": [
        {"id": m.pk, "at": timezone.localtime(m.created_at).strftime("%d %b %H:%M"), "from_staff": m.from_staff, "internal": m.internal,
         "author": (m.author.get_full_name() or m.author.username) if m.author else "", "body": m.body} for m in qs]})


@client_required
def client_messages_json(request, pk):
    return _messages_json(request, get_object_or_404(Ticket, pk=pk, client=request.client), False)


# ---------------------------------------------------------------- staff

def _seniors():
    """Who a ticket can be escalated to."""
    from django.contrib.auth import get_user_model
    from django.db.models import Q
    return list(get_user_model().objects.filter(Q(is_superuser=True) | Q(groups__name__in=("Owner", "Compliance", "Finance")), is_staff=True, is_active=True).distinct().order_by("username"))


@staff_required
def complaint_register(request):
    """Every complaint with how it was settled, as regulators ask to see it."""
    rows = Ticket.objects.filter(category=Ticket.Category.COMPLAINT).select_related("client__user", "assigned_to").order_by("-created_at")
    if request.GET.get("csv") == "1":
        import csv
        from django.http import HttpResponse
        out = HttpResponse(content_type="text/csv")
        out["Content-Disposition"] = 'attachment; filename="complaints.csv"'
        w = csv.writer(out)
        w.writerow(["ticket id", "opened", "client", "subject", "status", "escalated", "closed", "how it was settled"])
        for t in rows:
            w.writerow(spreadsheet_row([t.ref, f"{t.created_at:%Y-%m-%d %H:%M}", str(t.client), t.subject, t.get_status_display(),
                                        f"{t.escalated_at:%Y-%m-%d}" if t.escalated_at else "", f"{t.closed_at:%Y-%m-%d}" if t.closed_at else "", t.resolution]))
        return out
    return render(request, "support/complaints.html", {"tickets": rows})

@staff_required
def staff_tickets(request):
    status = request.GET.get("status", "")
    qs = Ticket.objects.select_related("client__user", "assigned_to").order_by("created_at", "pk")     # first raised, first answered
    if status == "needs_reply":
        qs = [t for t in qs.exclude(status=Ticket.Status.CLOSED) if t.needs_reply]
    elif status == "overdue":
        qs = [t for t in qs.exclude(status=Ticket.Status.CLOSED) if t.overdue]
    elif status == "complaints":
        qs = qs.filter(category=Ticket.Category.COMPLAINT)
    elif status == "escalated":
        qs = qs.filter(escalated_at__isnull=False).exclude(status=Ticket.Status.CLOSED)
    elif status:
        qs = qs.filter(status=status)
    else:
        qs = qs.exclude(status=Ticket.Status.CLOSED)
    from core.access import level
    return render(request, "support/staff_tickets.html", {"tickets": qs, "status": status, "statuses": Ticket.Status.choices,
                                                          "can_reply": level(request.user, "support") == "full"})


@staff_required
def staff_ticket(request, pk):
    ticket = get_object_or_404(Ticket.objects.select_related("client__user"), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action", "reply")
        if action == "reply":
            body = request.POST.get("body", "").strip()
            if body:
                _post_message(ticket, request.user, body, internal=request.POST.get("internal") == "on", request=request)
        elif action == "escalate":
            to = next((u for u in _seniors() if str(u.pk) == request.POST.get("to")), None)
            reason = request.POST.get("reason", "").strip()[:255]
            if to is None or not reason:
                messages.error(request, "Choose who to escalate to and say why.")
            else:
                ticket.escalated_at, ticket.escalated_to, ticket.escalation_reason = timezone.now(), to, reason
                ticket.assigned_to, ticket.priority = to, Ticket.Priority.URGENT
                ticket.save()
                log("ticket_escalated", actor=request.user, client=ticket.client, request=request, detail=f"#{ticket.pk} to {to.username}: {reason}"[:250])
                messages.success(request, f"Escalated to {to.get_full_name() or to.username}.")
        elif action == "category":
            if request.POST.get("category") in Ticket.Category.values:
                ticket.category = request.POST["category"]
                if not ticket.escalated_at:                       # an escalated ticket stays urgent
                    ticket.priority = Ticket.priority_for(ticket.category)
                ticket.save(update_fields=["category", "priority"])
        elif action == "close":
            resolution = request.POST.get("resolution", "").strip()
            if ticket.category == Ticket.Category.COMPLAINT and not (resolution or ticket.resolution):
                messages.error(request, "Write how the complaint was settled before closing it.")
                return redirect("staff_ticket", pk=pk)
            ticket.resolution = resolution[:2000] or ticket.resolution
            ticket.status, ticket.closed_at = Ticket.Status.CLOSED, timezone.now()
            ticket.save()
            log("ticket_closed", actor=request.user, client=ticket.client, request=request, detail=f"#{ticket.pk}")
        elif action == "reopen":
            ticket.status, ticket.closed_at = Ticket.Status.OPEN, None
            ticket.save()
        elif action == "assign":
            ticket.assigned_to = request.user
            ticket.save(update_fields=["assigned_to"])
        elif action == "priority":
            if request.POST.get("priority") in Ticket.Priority.values:
                ticket.priority = request.POST["priority"]
                ticket.save(update_fields=["priority"])
        return redirect("staff_ticket", pk=pk)
    from core.access import level
    return render(request, "support/thread.html", {"ticket": ticket, "msgs": ticket.messages.all(), "staff_view": True,
                                                   "can_reply": level(request.user, "support") == "full",
                                                   "poll_url": f"/support/staff/tickets/{pk}/messages.json", "priorities": Ticket.Priority.choices,
                                                   "categories": Ticket.Category.choices, "seniors": _seniors()})


@staff_required
def staff_messages_json(request, pk):
    return _messages_json(request, get_object_or_404(Ticket, pk=pk), True)
