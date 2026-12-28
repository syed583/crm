"""Sumsub pages: the webhook Sumsub calls with its answer, and the client's button to Sumsub's own face check."""

from __future__ import annotations

import json
import os

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core.decorators import role_required
from core.models import ROLE_OWNER

from . import company_aml, kyc_sumsub, sumsub
from .decorators import client_required
from .models import CompanyProfile, log


@csrf_exempt
@require_POST
def webhook(request):
    """Sumsub's answer. Checked with SUMSUB_WEBHOOK_SECRET (X-Payload-Digest). Without the secret the address does not exist."""
    secret = os.environ.get("SUMSUB_WEBHOOK_SECRET", "").strip()
    if not secret or not (kyc_sumsub.enabled() or company_aml.enabled()):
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
    outcome = company_aml.handle_webhook(data)           # a company's background check never touches KYC
    if outcome is None:
        outcome = kyc_sumsub.handle_webhook(data) if kyc_sumsub.enabled() else "ignored"
    return JsonResponse({"result": outcome})


@role_required(ROLE_OWNER)
def company_page(request):
    """The company background check (Sumsub AML screening and monitoring): on or off, and whether it is set up."""
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "on" and company_aml.problem():
            messages.error(request, "It cannot be switched on yet. " + company_aml.problem())
        elif action == "on":
            try:                                              # read-only: the level in .env must really exist in the Sumsub account
                found = company_aml.level_name() in sumsub.levels()
            except sumsub.SumsubError as exc:
                found, why = False, f"Could not confirm the level with Sumsub: {exc}"
            else:
                why = f"The level '{company_aml.level_name()}' in .env is not one of your Sumsub levels."
            if found:
                company_aml.set_on(True)
                log("settings_changed", actor=request.user, request=request, detail="Company background check (Sumsub) on")
                messages.success(request, "Company background check is ON. Owner or Compliance can send a company from its client page.")
            else:
                messages.error(request, "It cannot be switched on yet. " + why)
        elif action == "off":
            company_aml.set_on(False)
            log("settings_changed", actor=request.user, request=request, detail="Company background check (Sumsub) off")
            messages.success(request, "Company background check is OFF.")
        return redirect("sumsub_company_settings")
    companies = CompanyProfile.objects.all()
    return render(request, "core/sumsub_company.html", {
        "on": company_aml.is_on(), "problem": company_aml.problem(), "level": company_aml.level_name(), "keys": sumsub.configured(),
        "companies": companies.count(), "sent": companies.exclude(aml_applicant_id="").count(), "green": companies.filter(aml_answer="GREEN").count(),
        "red": companies.filter(aml_answer="RED").count()})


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
