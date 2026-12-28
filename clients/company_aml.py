"""Sumsub background check on a company client: sanctions, watchlists, adverse media, and Sumsub's ongoing monitoring.

Our own team verifies the company (documents, owners, directors). The CRM only sends the company's registered details to Sumsub, on a company
level whose KYB type is "AML Check" (set up by the Owner in the Sumsub dashboard, name in .env as SUMSUB_COMPANY_LEVEL_NAME). Sumsub's answer is
shown to the team; it never approves or rejects the client. Sent only when the Owner or Compliance presses the button, never by itself.
Only Sumsub's ids and answers are stored here; keys never appear in a log or message. Written from the public documentation (docs.sumsub.com).
"""

from __future__ import annotations

import os

from django.utils import timezone

from . import kyc_sumsub, sumsub
from .models import Client, CompanyProfile, log

SWITCH = "kyc_company_aml_on"


def level_name() -> str:
    return os.environ.get("SUMSUB_COMPANY_LEVEL_NAME", "").strip()


def is_on() -> bool:
    from core.models import Setting
    return Setting.get(SWITCH) == "1"


def set_on(on: bool) -> None:
    from core.models import Setting
    Setting.set(SWITCH, "1" if on else "0")


def problem() -> str:
    """Why the company check cannot be used now, in plain words; empty when it can."""
    if not sumsub.configured():
        return "The Sumsub app token and secret key are not both in .env."
    if not level_name():
        return "SUMSUB_COMPANY_LEVEL_NAME is empty in .env (the company level with KYB type AML Check)."
    return ""


def enabled() -> bool:
    return is_on() and not problem()


def external_id(client: Client) -> str:
    return f"stg-company-{client.pk}"


def _company(profile: CompanyProfile) -> dict:
    return {"companyName": profile.company_name, "registrationNumber": profile.registration_number,
            "country": kyc_sumsub.iso3(profile.country_of_incorporation), "legalAddress": profile.address, "website": profile.website}


def _store(profile: CompanyProfile, *, status: str = "", answer: str = "", note: str = "") -> None:
    profile.aml_review_status, profile.aml_answer, profile.aml_note = status[:20], answer, note[:255]
    profile.aml_checked_at = timezone.now()
    profile.save(update_fields=["aml_review_status", "aml_answer", "aml_note", "aml_checked_at"])


def send(client: Client, *, actor=None, request=None, send=None) -> bool:
    """Send the company's details to Sumsub and ask for the check. True when Sumsub has it. A failure is written on the company and in the log."""
    if not enabled() or client.entity_type != Client.Entity.COMPANY:
        return False
    profile = getattr(client, "company", None)
    if profile is None:
        return False
    try:
        if not profile.aml_applicant_id:
            profile.aml_applicant_id = sumsub.create_company_applicant(external_id(client), level_name(), _company(profile), send=send)
            profile.save(update_fields=["aml_applicant_id"])
            log("sumsub_company_created", actor=actor, client=client, request=request, detail=f"applicant {profile.aml_applicant_id}")
        sumsub.request_check(profile.aml_applicant_id, send=send)
    except sumsub.StepsMissing as exc:
        _store(profile, status="init", note=f"Sumsub needs more before it checks: {exc}.")
        log("sumsub_company_waiting", actor=actor, client=client, request=request, detail=profile.aml_note)
        return True
    except sumsub.SumsubError as exc:
        _store(profile, status=profile.aml_review_status, answer=profile.aml_answer, note=f"Sending to Sumsub failed: {exc}")
        log("sumsub_error", actor=actor, client=client, request=request, detail=profile.aml_note)
        return False
    _store(profile, status="pending")
    log("sumsub_company_check_requested", actor=actor, client=client, request=request, detail=profile.company_name[:100])
    return True


def apply_review(profile: CompanyProfile, review_status: str, result: dict, *, request=None) -> str:
    """Store Sumsub's screening answer on the company. Nothing here touches the client's KYC."""
    answer = str((result or {}).get("reviewAnswer") or "").upper()
    answer = answer if answer in ("GREEN", "RED") and review_status in kyc_sumsub.FINAL_STATUSES else ""
    before = profile.aml_answer
    _store(profile, status=review_status or "", answer=answer, note=kyc_sumsub._reason(result) if answer == "RED" else "")
    if answer != before and answer:
        log("sumsub_company_answer", client=profile.client, request=request,
            detail=("No hits." if answer == "GREEN" else "Hits or rejected: ") + (profile.aml_note[:150] if answer == "RED" else ""))
    return answer or "waiting"


def refresh(client: Client, *, request=None, send=None) -> str:
    profile = getattr(client, "company", None)
    if profile is None or not profile.aml_applicant_id or not enabled():
        return "nothing to ask"
    try:
        review = sumsub.applicant_review(profile.aml_applicant_id, send=send)
    except sumsub.SumsubError as exc:
        _store(profile, status=profile.aml_review_status, answer=profile.aml_answer, note=f"Could not read Sumsub's answer: {exc}")
        return "error"
    return apply_review(profile, review["reviewStatus"], review["reviewResult"], request=request)


def handle_webhook(data: dict) -> str | None:
    """A message about a company applicant (ours start with stg-company-). None means it is not about a company."""
    applicant_id = str(data.get("applicantId") or "")
    profile = CompanyProfile.objects.filter(aml_applicant_id=applicant_id).select_related("client").first() if applicant_id else None
    if profile is None:
        external = str(data.get("externalUserId") or "")
        if not external.startswith("stg-company-"):
            return None
        if not external[12:].isdigit():
            return "unknown company"
        profile = CompanyProfile.objects.filter(client_id=int(external[12:])).select_related("client").first()
        if profile is None:
            return "unknown company"
        if not profile.aml_applicant_id and applicant_id:
            profile.aml_applicant_id = applicant_id[:64]
            profile.save(update_fields=["aml_applicant_id"])
    return apply_review(profile, str(data.get("reviewStatus") or ""), data.get("reviewResult") or {})
