"""The client's TRDGO page: TRDGO inside the CRM, signed in by the CRM (see clients/trdgo.py)."""

from __future__ import annotations

import logging

from django.http import Http404, JsonResponse
from django.shortcuts import render



from . import trdgo
from .decorators import client_required
from .models import log

logger = logging.getLogger(__name__)


@client_required
def trdgo_page(request):
    if not trdgo.configured():
        return render(request, "clients/trdgo.html", {"on": False})
    return render(request, "clients/trdgo.html", {"on": True})


@client_required
def trdgo_link(request):
    """A new link every time (each works once, for about a minute). Never cached, never stored, never logged."""
    if not trdgo.configured():
        raise Http404()
    try:
        url = trdgo.link_for(request.client)
    except trdgo.TrdgoError as err:
        logger.warning("TRDGO link failed: status %s", err.status)
        message = "TRDGO has no account for you yet." if err.status == 404 else "TRDGO is not available just now. Please try again in a moment."
        return JsonResponse({"error": message}, status=502)
    log("trdgo_opened", actor=request.user, client=request.client, request=request)
    response = JsonResponse({"url": url})
    response["Cache-Control"] = "no-store"
    return response
