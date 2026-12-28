"""The address a monitor (or the update script) asks to find out whether the CRM is alive: it answers ok only when the database answers."""

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .models import Setting


@require_GET
@never_cache
def healthz(request):
    try:
        Setting.objects.exists()
    except Exception:
        return JsonResponse({"ok": False}, status=503)
    return JsonResponse({"ok": True})
