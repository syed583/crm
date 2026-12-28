"""Sumsub identity verification: signed requests, an applicant for each client, the link for the verification screen, and webhook checks.

Written from the public documentation (docs.sumsub.com). The app token and secret key come from .env (SUMSUB_APP_TOKEN, SUMSUB_SECRET_KEY)
and are never logged, printed or put in an error message. Nothing in the CRM's KYC flow calls this yet.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from core.breaker import Breaker
import uuid

DEFAULT_BASE = "https://api.sumsub.com"


class SumsubError(Exception):
    """Sumsub refused the call, or could not be reached. The text is safe to show to staff."""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def configured() -> bool:
    return bool(_env("SUMSUB_APP_TOKEN") and _env("SUMSUB_SECRET_KEY"))


def level_name() -> str:
    return _env("SUMSUB_LEVEL_NAME")


def base_url() -> str:
    return (_env("SUMSUB_BASE_URL") or DEFAULT_BASE).rstrip("/")


def sign(secret: str, ts: str, method: str, uri: str, body: bytes = b"") -> str:
    """HMAC-SHA256, lowercase hex, over: timestamp + METHOD + the request address (from the first slash, with its query) + the body exactly as sent."""
    return hmac.new(secret.encode(), ts.encode() + method.upper().encode() + uri.encode() + body, hashlib.sha256).hexdigest()


BREAKER = Breaker("Sumsub")


def _send(method: str, uri: str, body: bytes, headers: dict, timeout: int = 25):
    BREAKER.check(SumsubError, "Sumsub")
    request = urllib.request.Request(base_url() + uri, data=body or None, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            out = answer.status, answer.read()
        BREAKER.good()
        return out
    except urllib.error.HTTPError as exc:
        BREAKER.bad() if exc.code >= 500 else BREAKER.good()
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError):
        BREAKER.bad()
        raise SumsubError("Sumsub could not be reached. Nothing was changed; try again.") from None


def call(method: str, uri: str, payload: dict | None = None, *, raw_body: bytes | None = None, content_type: str = "",
         send=None, now=None) -> tuple[int, dict]:
    """One signed call. Returns (HTTP status, decoded JSON). `send` and `now` are replaced in tests."""
    if not configured():
        raise SumsubError("Sumsub is not set up: put SUMSUB_APP_TOKEN and SUMSUB_SECRET_KEY in .env.")
    if raw_body is not None:
        body = raw_body
    else:
        body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b""
        content_type = "application/json"
    ts = str(int(now if now is not None else time.time()))
    headers = {"X-App-Token": _env("SUMSUB_APP_TOKEN"), "X-App-Access-Ts": ts, "X-App-Access-Sig": sign(_env("SUMSUB_SECRET_KEY"), ts, method, uri, body),
               "Accept": "application/json", "User-Agent": "stg-crm"}
    if body:
        headers["Content-Type"] = content_type
    status, raw = (send or _send)(method.upper(), uri, body, headers)
    try:
        data = json.loads(raw.decode() or "{}")
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {"items": data}


def check_connection(*, send=None, now=None) -> tuple[bool, str]:
    """A read-only test of the token and the secret: ask for an applicant that does not exist. "Not found" means the signature was accepted."""
    status, data = call("GET", "/resources/applicants/-;externalUserId=crm-connection-check/one", send=send, now=now)
    if status in (200, 404):
        return True, "Connected: Sumsub accepted the app token and the secret key."
    if status in (401, 403):
        return False, "Sumsub refused the app token or the secret key (HTTP %d). Check both in .env, and that the token is not revoked." % status
    return False, f"Sumsub answered with HTTP {status}."


def _q(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


def create_applicant(external_user_id: str, level_name: str, info: dict | None = None, *, send=None) -> str:
    """Make (or find) the applicant for a client. Returns Sumsub's applicant id. external_user_id is our own id for the client.
    info may hold email, phone and fixedInfo (firstName, lastName, dob, country as ISO alpha-3)."""
    body = {"externalUserId": external_user_id, **{k: v for k, v in (info or {}).items() if v}}
    status, data = call("POST", f"/resources/applicants?levelName={_q(level_name)}", body, send=send)
    if status in (200, 201) and data.get("id"):
        return str(data["id"])
    if status == 409:                     # already exists: look it up
        status, data = call("GET", f"/resources/applicants/-;externalUserId={_q(external_user_id)}/one", send=send)
        if status == 200 and data.get("id"):
            return str(data["id"])
    raise SumsubError(f"Sumsub could not make the applicant (HTTP {status}{_why(data)}).")


def create_company_applicant(external_user_id: str, level_name: str, company: dict, *, send=None) -> str:
    """Make (or find) a company applicant on a company level. company: companyName, registrationNumber, country (ISO alpha-3), legalAddress, website.
    Returns Sumsub's applicant id. Written from the public documentation; the first real call is the test."""
    body = {"externalUserId": external_user_id, "type": "company",
            "info": {"companyInfo": {k: v for k, v in company.items() if v}}}
    status, data = call("POST", f"/resources/applicants?levelName={_q(level_name)}", body, send=send)
    if status in (200, 201) and data.get("id"):
        return str(data["id"])
    if status == 409:
        status, data = call("GET", f"/resources/applicants/-;externalUserId={_q(external_user_id)}/one", send=send)
        if status == 200 and data.get("id"):
            return str(data["id"])
    raise SumsubError(f"Sumsub could not make the company applicant (HTTP {status}{_why(data)}).")


def _why(data: dict) -> str:
    """Sumsub's own short reason, if it gave one. It never contains our keys."""
    text = str(data.get("description") or "").strip()
    return f": {text[:120]}" if text else ""


def upload_document(applicant_id: str, id_doc_type: str, country: str, file_name: str, content: bytes, content_type: str,
                    sub_type: str = "", *, send=None, now=None) -> None:
    """Add one document image to the applicant. The bytes go straight from memory to Sumsub; nothing is written to disk."""
    meta = {"idDocType": id_doc_type, "country": country}
    if sub_type:
        meta["idDocSubType"] = sub_type
    boundary = "----crm" + uuid.uuid4().hex
    safe_name = "".join(ch for ch in (file_name or "document") if ch.isalnum() or ch in "._-")[:80] or "document"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"metadata\"\r\n\r\n{json.dumps(meta)}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"content\"; filename=\"{safe_name}\"\r\n"
            f"Content-Type: {content_type or 'application/octet-stream'}\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
    status, data = call("POST", f"/resources/applicants/{_q(applicant_id)}/info/idDoc", raw_body=body,
                        content_type=f"multipart/form-data; boundary={boundary}", send=send, now=now)
    if status not in (200, 201):
        raise SumsubError(f"Sumsub did not accept the {id_doc_type.lower().replace('_', ' ')} (HTTP {status}{_why(data)}).")


class StepsMissing(SumsubError):
    """Sumsub needs more before it reviews: usually the live face check the client does on Sumsub's own page."""


def request_check(applicant_id: str, *, send=None) -> None:
    """Ask Sumsub to review the applicant now that the documents are in."""
    status, data = call("POST", f"/resources/applicants/{_q(applicant_id)}/status/pending", send=send)
    if status == 409 and "required" in str(data.get("description", "")).lower():
        import re
        steps = re.findall(r"[A-Z_]{4,}", str(data.get("description", "")))
        raise StepsMissing(", ".join(s.replace("_", " ").lower() for s in steps) or "more steps")
    if status not in (200, 201):
        raise SumsubError(f"Sumsub did not start the check (HTTP {status}{_why(data)}).")


def applicant_review(applicant_id: str, *, send=None) -> dict:
    """Read-only: the applicant's review. Returns {"reviewStatus": ..., "reviewResult": {...}}."""
    status, data = call("GET", f"/resources/applicants/{_q(applicant_id)}/one", send=send)
    if status != 200:
        raise SumsubError(f"Sumsub did not give the applicant's status (HTTP {status}{_why(data)}).")
    review = data.get("review") or {}
    return {"reviewStatus": review.get("reviewStatus") or "", "reviewResult": review.get("reviewResult") or {}}


def websdk_link(external_user_id: str, level_name: str, ttl_seconds: int = 1800, *, send=None) -> str:
    """A link to Sumsub's own page where the client does the steps Sumsub runs itself, such as the live face check."""
    status, data = call("POST", "/resources/sdkIntegrations/levels/-/websdkLink",
                        {"levelName": level_name, "userId": external_user_id, "ttlInSecs": ttl_seconds}, send=send)
    if status in (200, 201) and data.get("url"):
        return str(data["url"])
    raise SumsubError(f"Sumsub did not give the verification link (HTTP {status}{_why(data)}).")


def levels(*, send=None) -> list[str]:
    """Read-only: the names of the verification levels set up in the Sumsub account."""
    status, data = call("GET", "/resources/applicants/-/levels", send=send)
    if status != 200:
        raise SumsubError(f"Sumsub did not list the levels (HTTP {status}{_why(data)}).")
    items = data.get("items") or (data.get("list") or {}).get("items") or []
    return [str(i.get("name")) for i in items if isinstance(i, dict) and i.get("name")]


def access_token(external_user_id: str, level_name: str, ttl_seconds: int = 1800, *, send=None) -> str:
    """A short-lived token for the verification screen (the Sumsub web SDK) of one client."""
    status, data = call("POST", "/resources/accessTokens/sdk", {"userId": external_user_id, "levelName": level_name, "ttlInSecs": ttl_seconds}, send=send)
    if status in (200, 201) and data.get("token"):
        return str(data["token"])
    raise SumsubError(f"Sumsub did not give a verification token (HTTP {status}).")


_DIGESTS = {"HMAC_SHA1_HEX": hashlib.sha1, "HMAC_SHA256_HEX": hashlib.sha256, "HMAC_SHA512_HEX": hashlib.sha512}


def webhook_is_genuine(raw_body: bytes, digest: str, algorithm: str, secret: str) -> bool:
    """Sumsub signs every webhook: HMAC of the raw body with the webhook secret, sent in X-Payload-Digest (algorithm in X-Payload-Digest-Alg)."""
    hasher = _DIGESTS.get((algorithm or "").upper())
    if hasher is None or not secret or not digest:
        return False
    return hmac.compare_digest(hmac.new(secret.encode(), raw_body, hasher).hexdigest(), digest.strip().lower())
