"""Sumsub pages: the webhook Sumsub calls with its answer, and the client's button to Sumsub's own face check."""

from __future__ import annotations

import json
import os

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import kyc_sumsub, sumsub
from .decorators import client_required
from .models import log


@csrf_exempt
@require_POST
def webhook(request):
    """Sumsub's answer. Checked with SUMSUB_WEBHOOK_SECRET (X-Payload-Digest). Without the secret the address does not exist."""
    secret = os.environ.get("SUMSUB_WEBHOOK_SECRET", "").strip()
    if not secret or not kyc_sumsub.enabled():
        raise Http404
    body = request.body
    if len(body) > 100_000 or not sumsub.webhook_is_genuine(body, request.headers.get("X-Payload-Digest", ""),
                                                             request.headers.get("X-Payload-Digest-Alg", "HMAC_SHA1_HEX"), secret):
        return JsonResponse({"result": "bad signature"}, status=403)
    try:
        data = json.loads(body)
    except ValueError:
        return JsonResponse({"result": "bad message"}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"result": "bad message"}, status=400)
    outcome = kyc_sumsub.handle_webhook(data)
    return JsonResponse({"result": outcome})


@client_required
@require_POST
def face_check(request):
    """Open Sumsub's own page for the steps Sumsub runs itself (the live face check). The CRM only starts it."""
    client = request.client
    if not kyc_sumsub.enabled() or not client.sumsub_applicant_id:
        messages.error(request, "The online face check is not available right now.")
        return redirect("client_kyc")
    try:
        url = sumsub.websdk_link(kyc_sumsub.external_id(client), sumsub.level_name())
    except sumsub.SumsubError:
        log("sumsub_error", actor=request.user, client=client, request=request, detail="face check link not given")
        messages.error(request, "The face check could not be opened. Please try again in a few minutes.")
        return redirect("client_kyc")
    log("sumsub_face_check_opened", actor=request.user, client=client, request=request)
    return redirect(url)
