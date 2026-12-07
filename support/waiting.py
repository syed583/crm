"""How many support conversations are waiting for a staff reply (shown as a number in the admin menu)."""

from django.db.models import F, Q
from django.http import JsonResponse

from clients.decorators import staff_required

from .models import Ticket


def waiting_count() -> int:
    return Ticket.objects.exclude(status="closed").filter(
        Q(last_staff_message_at__isnull=True) | Q(last_client_message_at__gt=F("last_staff_message_at"))).count()


@staff_required
def waiting_json(request):
    return JsonResponse({"waiting": waiting_count()})
