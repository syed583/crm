"""Sumsub as the main identity check, alongside the CRM's own KYC.

- When a client's KYC is submitted, start(): make the Sumsub applicant, upload the documents already stored in the CRM (ID, back side,
  proof of address, selfie), and ask Sumsub to review. The applicant id is kept on the client.
- Sumsub's answer comes by webhook (handle_webhook) or, until the server has a public address, by refresh() when staff open the client.
- GREEN approves the KYC only when the CRM's own checks are also complete. RED rejects it with Sumsub's reason.
- Nobody can approve a client while Sumsub is on and its answer is not GREEN (services.review_kyc).

Nothing here prints or logs the token, the secret or any document content. Document bytes are read from the existing upload folder
into memory and sent; no copy is written anywhere.
"""

from __future__ import annotations

import mimetypes
from collections import Counter

from django.utils import timezone

from core.countries import COUNTRIES

from . import sumsub
from .models import Client, KYCDocument, log

SWITCH = "kyc_sumsub_on"

ISO3 = dict(zip("AF AL DZ AD AO AG AR AM AU AT AZ BS BH BD BB BY BE BZ BJ BT BO BA BW BR BN BG BF BI KH CM CA CV CF TD CL CN CO KM CG CD CR CI HR CU CY CZ "
                "DK DJ DM DO EC EG SV GQ ER EE SZ ET FJ FI FR GA GM GE DE GH GR GD GT GN GW GY HT HN HK HU IS IN ID IR IQ IE IL IT JM JP JO KZ KE KI KW KG "
                "LA LV LB LS LR LY LI LT LU MO MG MW MY MV ML MT MH MR MU MX FM MD MC MN ME MA MZ MM NA NR NP NL NZ NI NE NG KP MK NO OM PK PW PS PA PG PY "
                "PE PH PL PT QA RO RU RW KN LC VC WS SM ST SA SN RS SC SL SG SK SI SB SO ZA KR SS ES LK SD SR SE CH SY TW TJ TZ TH TL TG TO TT TN TR TM TV "
                "UG UA AE GB US UY UZ VU VE VN YE ZM ZW".split(),
                "AFG ALB DZA AND AGO ATG ARG ARM AUS AUT AZE BHS BHR BGD BRB BLR BEL BLZ BEN BTN BOL BIH BWA BRA BRN BGR BFA BDI KHM CMR CAN CPV CAF TCD "
                "CHL CHN COL COM COG COD CRI CIV HRV CUB CYP CZE DNK DJI DMA DOM ECU EGY SLV GNQ ERI EST SWZ ETH FJI FIN FRA GAB GMB GEO DEU GHA GRC GRD "
                "GTM GIN GNB GUY HTI HND HKG HUN ISL IND IDN IRN IRQ IRL ISR ITA JAM JPN JOR KAZ KEN KIR KWT KGZ LAO LVA LBN LSO LBR LBY LIE LTU LUX MAC "
                "MDG MWI MYS MDV MLI MLT MHL MRT MUS MEX FSM MDA MCO MNG MNE MAR MOZ MMR NAM NRU NPL NLD NZL NIC NER NGA PRK MKD NOR OMN PAK PLW PSE PAN "
                "PNG PRY PER PHL POL PRT QAT ROU RUS RWA KNA LCA VCT WSM SMR STP SAU SEN SRB SYC SLE SGP SVK SVN SLB SOM ZAF KOR SSD ESP LKA SDN SUR SWE "
                "CHE SYR TWN TJK TZA THA TLS TGO TON TTO TUN TUR TKM TUV UGA UKR ARE GBR USA URY UZB VUT VEN VNM YEM ZMB ZWE".split()))
_ISO2_BY_NAME = {name.lower(): code for code, name, _ in COUNTRIES}

Type = KYCDocument.Type
# CRM document type -> (Sumsub idDocType, side). The back side takes the type of the front the client gave.
DOCS = {
    Type.PASSPORT: ("PASSPORT", ""),
    Type.NATIONAL_ID: ("ID_CARD", "FRONT_SIDE"),
    Type.DRIVING_LICENCE: ("DRIVERS", "FRONT_SIDE"),
    Type.PROOF_OF_ADDRESS: ("UTILITY_BILL", ""),
    Type.SELFIE: ("SELFIE", ""),
}
FINAL_STATUSES = ("completed",)


def iso3(country: str) -> str:
    """'AE', 'United Arab Emirates' or 'ARE' -> 'ARE'. Empty if unknown."""
    value = (country or "").strip()
    if len(value) == 3 and value.upper() in ISO3.values():
        return value.upper()
    code = value.upper() if len(value) == 2 else _ISO2_BY_NAME.get(value.lower(), "")
    return ISO3.get(code, "")


def is_on() -> bool:
    from core.models import Setting
    return Setting.get(SWITCH) == "1"


def set_on(on: bool) -> None:
    from core.models import Setting
    Setting.set(SWITCH, "1" if on else "0")


def problem() -> str:
    """Why Sumsub cannot be used now, in plain words; empty when it can."""
    if not sumsub.configured():
        return "The Sumsub app token and secret key are not both in .env."
    if not sumsub.level_name():
        return "SUMSUB_LEVEL_NAME is empty in .env."
    return ""


def enabled() -> bool:
    """On for clients: the Owner switched it on and the keys and level are set."""
    return is_on() and not problem()


def person_flow(client: Client) -> bool:
    """Sumsub's own identity check decides this client. A company is not checked as a person: our team verifies it, and Sumsub only does the
    background check on the company (clients/company_aml.py)."""
    return enabled() and client.entity_type != Client.Entity.COMPANY


def external_id(client: Client) -> str:
    return f"stg-client-{client.pk}"


def _info(client: Client) -> dict:
    user = client.user
    fixed = {"firstName": user.first_name, "lastName": user.last_name,
             "dob": client.date_of_birth.isoformat() if client.date_of_birth else "", "country": iso3(client.country)}
    return {"email": user.email, "phone": client.phone, "fixedInfo": {k: v for k, v in fixed.items() if v}}


def _documents(client: Client) -> list[tuple[KYCDocument, str, str]]:
    """The documents to send, newest of each kind, never one the team rejected."""
    usable = client.documents.exclude(status=KYCDocument.Status.REJECTED).order_by("-uploaded_at")
    chosen, seen = [], set()
    front_type = ""
    for doc in usable:
        if doc.doc_type in seen or (doc.doc_type not in DOCS and doc.doc_type != Type.ID_BACK):
            continue
        seen.add(doc.doc_type)
        chosen.append(doc)
    out = []
    for doc in chosen:
        if doc.doc_type in (Type.NATIONAL_ID, Type.DRIVING_LICENCE) and not front_type:
            front_type = DOCS[doc.doc_type][0]
    for doc in chosen:
        if doc.doc_type == Type.ID_BACK:
            if front_type:
                out.append((doc, front_type, "BACK_SIDE"))
        else:
            out.append((doc, *DOCS[doc.doc_type]))
    return out


def _fail(client: Client, text: str, request=None) -> None:
    client.sumsub_note = text[:255]
    client.sumsub_checked_at = timezone.now()
    client.save(update_fields=["sumsub_note", "sumsub_checked_at"])
    log("sumsub_error", client=client, request=request, detail=text)


def start(client: Client, *, actor=None, request=None, send=None) -> bool:
    """Make the applicant, send the documents and ask for the review. Returns True when Sumsub has it all.
    A failure is written on the client and in the audit log; it never blocks the CRM's own flow."""
    if not enabled():
        return False
    country = iso3(client.country)
    try:
        if not client.sumsub_applicant_id:
            client.sumsub_applicant_id = sumsub.create_applicant(external_id(client), sumsub.level_name(), _info(client), send=send)
            client.save(update_fields=["sumsub_applicant_id"])
            log("sumsub_applicant_created", actor=actor, client=client, request=request, detail=f"applicant {client.sumsub_applicant_id}")
        sent = []
        for doc, doc_type, side in _documents(client):
            with doc.file.open("rb") as handle:             # read into memory from the existing upload folder only
                content = handle.read()
            kind = mimetypes.guess_type(doc.file.name)[0] or "application/octet-stream"
            sumsub.upload_document(client.sumsub_applicant_id, doc_type, country, doc.original_name or doc.file.name.rsplit("/", 1)[-1],
                                   content, kind, side, send=send)
            del content
            sent.append(doc.get_doc_type_display())
        sumsub.request_check(client.sumsub_applicant_id, send=send)
    except sumsub.StepsMissing as exc:
        # normal: Sumsub starts by itself once the client finishes its page (the live face check, and anything else it asks)
        client.sumsub_review_status, client.sumsub_answer, client.sumsub_reject_type = "init", "", ""
        client.sumsub_note = f"Documents sent. Waiting for the client to finish on Sumsub's page: {exc}."[:255]
        client.sumsub_checked_at = timezone.now()
        client.save(update_fields=["sumsub_review_status", "sumsub_answer", "sumsub_reject_type", "sumsub_note", "sumsub_checked_at"])
        log("sumsub_waiting_for_client", actor=actor, client=client, request=request, detail=client.sumsub_note)
        return True
    except sumsub.SumsubError as exc:
        _fail(client, f"Sending to Sumsub failed: {exc}", request)
        return False
    except OSError:
        _fail(client, "Sending to Sumsub failed: a stored document could not be read.", request)
        return False
    client.sumsub_review_status, client.sumsub_answer, client.sumsub_reject_type = "pending", "", ""
    client.sumsub_note, client.sumsub_checked_at = "", timezone.now()
    client.save(update_fields=["sumsub_review_status", "sumsub_answer", "sumsub_reject_type", "sumsub_note", "sumsub_checked_at"])
    log("sumsub_check_requested", actor=actor, client=client, request=request, detail=f"{len(sent)} document(s): " + ", ".join(sent))
    return True


def _reason(result: dict) -> str:
    """Sumsub's own words first, then its label codes in [brackets] (explain() turns them into plain English). Kept to 255 characters, the labels never cut in half."""
    text = (result.get("clientComment") or result.get("moderationComment") or "").strip()
    labels = ", ".join(str(x) for x in (result.get("rejectLabels") or []))
    if text and labels:
        tail = f" [{labels}]"
        return (text[:255 - len(tail)].rstrip() + tail) if len(tail) < 120 else text[:255]
    return (text or labels or "Sumsub did not pass the check.")[:255]


# What Sumsub's reject labels mean, in plain words (our reading of the label names; Sumsub's own comment is always shown first and decides).
REASONS = {
    "FORGERY": "The document looks forged or altered.", "FAKE": "The document looks fake.", "GRAPHIC_EDITOR": "The image shows signs of editing.",
    "DOCUMENT_TEMPLATE": "The document does not match a real ID of that country.", "ID_INVALID": "The ID is not valid.",
    "BAD_PROOF_OF_ADDRESS": "The proof of address is not acceptable (too old, unreadable, or not an accepted kind).",
    "BAD_PROOF_OF_IDENTITY": "The ID document is not acceptable.", "BAD_PROOF_OF_PAYMENT": "The proof of payment is not acceptable.",
    "SELFIE_MISMATCH": "The selfie does not match the photo on the ID.", "BAD_FACE_MATCHING": "The face does not match the photo on the ID.",
    "BAD_SELFIE": "The selfie is not usable.", "BAD_VIDEO_SELFIE": "The video selfie is not usable.", "FRAUDULENT_LIVENESS": "The liveness check looked like a fake (a photo or a video of a photo).",
    "FRAUDULENT_PATTERNS": "Sumsub saw patterns it links to fraud.", "LOW_QUALITY": "The photo or scan is too poor to read.", "NOT_READABLE": "The document cannot be read.",
    "UNSATISFACTORY_PHOTOS": "The photos are not good enough (blur, glare, cut-off corners).", "SCREENSHOTS": "A screenshot was sent instead of a photo of the document.",
    "BLACK_AND_WHITE": "The document was sent in black and white.", "EXPIRATION_DATE": "The document has expired.", "EXPIRATION": "The document has expired.",
    "INCOMPLETE_DOCUMENT": "The document is incomplete (a page or side is missing).", "DOCUMENT_PAGE_MISSING": "A page or side of the document is missing.",
    "DOCUMENT_MISSING": "A required document was not sent.", "DOCUMENT_DAMAGED": "The document is damaged.", "NOT_DOCUMENT": "The file sent is not a document.",
    "UNFILLED_ID": "The ID is not signed or not filled in.", "REQUESTED_DATA_MISMATCH": "The details entered do not match the document.",
    "INCONSISTENT_PROFILE": "The details given do not agree with each other.", "PROBLEMATIC_APPLICANT_DATA": "Some applicant details are a problem (name, date of birth ...).",
    "AGE_REQUIREMENT_MISMATCH": "The applicant is under the allowed age.", "WRONG_USER_REGION": "The applicant's country is not accepted.",
    "DUPLICATE": "This person or company is already registered.", "SANCTIONS": "The person or company is on a sanctions list.", "PEP": "The person is a politically exposed person.",
    "ADVERSE_MEDIA": "Negative news was found about the person or company.", "CRIMINAL": "A criminal record or case was found.", "BLACKLIST": "The person or company is on a blacklist.",
    "BLOCKLIST": "The person or company is on a blocklist.", "THIRD_PARTY_INVOLVED": "Another person took part in the check.", "SPAM": "Sumsub treated the application as spam.",
    "ADDITIONAL_DOCUMENT_REQUIRED": "Sumsub needs one more document.", "NOT_ALL_CHECKS_COMPLETED": "Some checks were not completed.",
    "UNSUITABLE_ENV": "The place where the photo was taken is not suitable.", "UNSUPPORTED_LANGUAGE": "The document is in a language Sumsub does not support.",
    "DB_DATA_MISMATCH": "The details do not match official records.", "DB_DATA_NOT_FOUND": "The details were not found in official records.",
}
TYPE_TEXT = {"RETRY": "Sumsub allows another try: the client can fix it and send again.", "FINAL": "Sumsub says this is final: it will not accept another try."}


def explain(note: str, reject_type: str = "") -> dict:
    """Sumsub's saved reason in a form people can read: {"comment": Sumsub's own words, "codes": [{"code", "meaning"}], "type_text"}. Old rows that hold only label codes work too."""
    import re
    text = (note or "").strip()
    codes: list[str] = []
    m = re.search(r"\s*\[([A-Z0-9_ ,]+)\]\s*$", text)
    if m:
        codes = [c.strip() for c in m.group(1).split(",") if c.strip()]
        text = text[:m.start()].strip()
    elif text and all(re.fullmatch(r"[A-Z0-9_]+", p.strip()) for p in text.split(",")):
        codes, text = [p.strip() for p in text.split(",")], ""
    return {"comment": text, "type_text": TYPE_TEXT.get(reject_type, ""),
            "codes": [{"code": c, "meaning": REASONS.get(c) or c.replace("_", " ").capitalize() + "."} for c in codes]}


def apply_review(client: Client, review_status: str, result: dict, *, request=None) -> str:
    """Store Sumsub's answer and move the client's KYC. Returns what happened, in a few words."""
    from . import onboarding
    from .services import review_kyc
    answer = str((result or {}).get("reviewAnswer") or "").upper()
    client.sumsub_review_status = (review_status or "")[:20]
    client.sumsub_answer = answer if answer in ("GREEN", "RED") and review_status in FINAL_STATUSES else ""
    client.sumsub_reject_type = str((result or {}).get("reviewRejectType") or "")[:8] if client.sumsub_answer == "RED" else ""
    client.sumsub_note = _reason(result) if client.sumsub_answer == "RED" else ""
    client.sumsub_checked_at = timezone.now()
    client.save(update_fields=["sumsub_review_status", "sumsub_answer", "sumsub_reject_type", "sumsub_note", "sumsub_checked_at"])
    if client.sumsub_answer == "GREEN":
        # Sumsub's answer is the decision. A client Sumsub itself rejected earlier (nobody on staff did) is approved when Sumsub now says GREEN.
        by_sumsub = client.kyc_status == Client.KYC.REJECTED and client.kyc_reviewed_by_id is None
        if client.kyc_status != Client.KYC.PENDING and not by_sumsub:
            return "green"
        lacking = onboarding.missing(client)
        if lacking:
            log("sumsub_green", client=client, request=request, detail="Sumsub GREEN; CRM still needs: " + ", ".join(lacking))
            return "green, CRM checks still open"
        _approve(client, request, "Sumsub GREEN: KYC approved")
        return "approved"
    if client.sumsub_answer == "RED":
        by_staff = client.kyc_status == Client.KYC.APPROVED and client.kyc_reviewed_by_id is not None      # a person approved this client: Sumsub's RED does not undo it
        if by_staff:
            log("sumsub_red_ignored", client=client, request=request, detail="Sumsub RED arrived after a staff approval; the approval stands")
        elif client.kyc_status in (Client.KYC.PENDING, Client.KYC.APPROVED):
            prefix = "Please fix and send again: " if client.sumsub_reject_type == "RETRY" else ""
            review_kyc(client, approve=False, reviewer=None, reason=(prefix + client.sumsub_note)[:255], request=request)
        log("sumsub_red", client=client, request=request, detail=f"Sumsub RED ({client.sumsub_reject_type or 'no type'})")
        return "red, staff approval stands" if by_staff else "rejected"
    return client.sumsub_review_status or "waiting"


def _approve(client: Client, request, note: str) -> None:
    """Approve on Sumsub's GREEN alone (no reviewer), then open the live account the Owner set up for new verified clients, if any."""
    from . import onboarding
    from .services import review_kyc
    review_kyc(client, approve=True, reviewer=None, reason="", request=request)
    log("sumsub_green", client=client, request=request, detail=note)
    try:
        onboarding.auto_open_account(client, actor=None, request=request)
    except Exception as exc:                    # noqa: BLE001 - the approval stands; the account can be opened by hand
        log("auto_account_failed", client=client, request=request, detail=f"{type(exc).__name__}: {str(exc)[:200]}")


def finish_if_green(client: Client, *, request=None) -> bool:
    """Sumsub already said GREEN but the CRM's own declarations were still open: approve as soon as they are in."""
    from . import onboarding
    if not enabled() or client.sumsub_answer != "GREEN" or client.kyc_status != Client.KYC.PENDING or onboarding.missing(client):
        return False
    _approve(client, request, "Sumsub GREEN: KYC approved (application completed)")
    return True


def begin(client: Client, *, request=None, send=None) -> str:
    """Start the client's verification on Sumsub and return the address of Sumsub's own page, where the client does the whole check
    (ID, live face check, whatever the level asks). The CRM sends and stores no documents. Raises AccountRuleError when the client may
    not start (already approved, a final Sumsub RED, or declined by compliance) and SumsubError when Sumsub cannot be reached."""
    from .services import AccountRuleError, _sync_stage
    if not enabled():
        raise AccountRuleError("Online verification is not available right now.")
    if client.kyc_status == Client.KYC.APPROVED:
        raise AccountRuleError("You are already verified.")
    if client.kyc_status == Client.KYC.REJECTED and client.kyc_reviewed_by_id:
        raise AccountRuleError("Our compliance team declined this verification. Please contact support.")
    if client.sumsub_answer == "RED" and client.sumsub_reject_type == "FINAL":
        raise AccountRuleError("The verification partner gave a final decision that your identity could not be verified. Please contact support.")
    if not client.sumsub_applicant_id:
        client.sumsub_applicant_id = sumsub.create_applicant(external_id(client), sumsub.level_name(), _info(client), send=send)
        client.save(update_fields=["sumsub_applicant_id"])
        log("sumsub_applicant_created", actor=client.user, client=client, request=request, detail=f"applicant {client.sumsub_applicant_id}")
    if client.kyc_status != Client.KYC.PENDING:
        client.kyc_status, client.kyc_submitted_at, client.kyc_reject_reason = Client.KYC.PENDING, timezone.now(), ""
        # a new try: forget the earlier RED, so the page and the scheduled job ask Sumsub for the new answer
        client.sumsub_answer, client.sumsub_reject_type, client.sumsub_note, client.sumsub_review_status = "", "", "", "init"
        client.save(update_fields=["kyc_status", "kyc_submitted_at", "kyc_reject_reason", "sumsub_answer", "sumsub_reject_type", "sumsub_note",
                                   "sumsub_review_status"])
        log("kyc_submitted", actor=client.user, client=client, request=request, detail="verification started on Sumsub")
        _sync_stage(client)
    url = sumsub.websdk_link(external_id(client), sumsub.level_name(), send=send)
    log("sumsub_verification_opened", actor=client.user, client=client, request=request)
    return url


def refresh_waiting(limit: int = 50) -> str:
    """Ask Sumsub about every client who started and has no answer yet. A scheduled job, so GREEN approves even when the webhook cannot
    reach the server and nobody opens the client's page."""
    if not enabled():
        return "Sumsub is off"
    todo = list(Client.objects.filter(kyc_status=Client.KYC.PENDING).exclude(sumsub_applicant_id="").exclude(sumsub_answer__in=("GREEN", "RED"))[:limit])
    done = Counter(refresh(c) or "none" for c in todo)
    return f"{len(todo)} asked: " + (", ".join(f"{k} {n}" for k, n in sorted(done.items())) or "nobody waiting")


def refresh(client: Client, *, request=None, send=None) -> str:
    """Ask Sumsub for the applicant's status (read-only) and apply it. Used until the webhook can reach the server."""
    if not client.sumsub_applicant_id or not enabled():
        return ""
    try:
        review = sumsub.applicant_review(client.sumsub_applicant_id, send=send)
    except sumsub.SumsubError as exc:
        _fail(client, f"Status check failed: {exc}", request)
        return "error"
    return apply_review(client, review["reviewStatus"], review["reviewResult"], request=request)


def needs_refresh(client: Client) -> bool:
    return bool(client.sumsub_applicant_id) and enabled() and client.sumsub_answer not in ("GREEN", "RED")


def handle_webhook(data: dict) -> str:
    """One message from Sumsub, already checked for its signature."""
    applicant_id = str(data.get("applicantId") or "")
    client = Client.objects.filter(sumsub_applicant_id=applicant_id).first() if applicant_id else None
    if client is None:
        external = str(data.get("externalUserId") or "")
        if external.startswith("stg-client-") and external[11:].isdigit():
            client = Client.objects.filter(pk=int(external[11:])).first()
            if client and not client.sumsub_applicant_id and applicant_id:
                client.sumsub_applicant_id = applicant_id[:64]
                client.save(update_fields=["sumsub_applicant_id"])
    if client is None:
        return "unknown applicant"
    return apply_review(client, str(data.get("reviewStatus") or ""), data.get("reviewResult") or {})
