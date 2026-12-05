"""Tickets and live chat: client side and staff side share the thread; staff can add internal notes."""

from django.contrib import messages
from django.core.mail import send_mail
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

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
                    send_mail(f"[{Setting.get('company_name')}] Ticket #{ticket.pk}: {ticket.subject}", msg.body,
                              None, [to], fail_silently=True)
                    msg.emailed = True
                    msg.save(update_fields=["emailed"])
                except Exception:
                    pass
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
            t = Ticket.objects.create(client=request.client, subject=subject[:160],
                                      channel=channel if channel in Ticket.Channel.values else Ticket.Channel.TICKET)
            _post_message(t, request.user, body, request=request)
            log("ticket_opened", actor=request.user, client=request.client, request=request, detail=f"#{t.pk} {t.subject}")
            return redirect("client_ticket", pk=t.pk)
    return render(request, "support/client_tickets.html", {"tickets": tickets, "support_email": Setting.get("support_email")})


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
    since = int(request.GET.get("since", 0) or 0)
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

@staff_required
def staff_tickets(request):
    status = request.GET.get("status", "")
    qs = Ticket.objects.select_related("client__user", "assigned_to")
    if status == "needs_reply":
        qs = [t for t in qs.exclude(status=Ticket.Status.CLOSED) if t.needs_reply]
    elif status:
        qs = qs.filter(status=status)
    else:
        qs = qs.exclude(status=Ticket.Status.CLOSED)
    return render(request, "support/staff_tickets.html", {"tickets": qs, "status": status, "statuses": Ticket.Status.choices})


@staff_required
def staff_ticket(request, pk):
    ticket = get_object_or_404(Ticket.objects.select_related("client__user"), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action", "reply")
        if action == "reply":
            body = request.POST.get("body", "").strip()
            if body:
                _post_message(ticket, request.user, body, internal=request.POST.get("internal") == "on", request=request)
        elif action == "close":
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
    return render(request, "support/thread.html", {"ticket": ticket, "msgs": ticket.messages.all(), "staff_view": True,
                                                   "poll_url": f"/support/staff/tickets/{pk}/messages.json", "priorities": Ticket.Priority.choices})


@staff_required
def staff_messages_json(request, pk):
    return _messages_json(request, get_object_or_404(Ticket, pk=pk), True)
