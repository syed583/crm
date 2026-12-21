"""TRDGO (trdgo.ai): the client opens TRDGO inside the CRM without a second login.

The CRM has already checked who the client is, so it asks TRDGO for a one-time sign-in link for exactly that person
(POST https://trdgo.ai/api/v1/partner/sso, Authorization: Bearer <partner key>). The link works once, for about 60 seconds.
The key lives only in the server's .env as TRDGO_PARTNER_KEY: never in code, never in the browser, never in a log.
The link is never stored or logged either: it goes straight from TRDGO to the client's browser.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_URL = "https://trdgo.ai/api/v1/partner/sso"


class TrdgoError(Exception):
    """A refusal or no answer. The message is safe to show: it never holds the key or the link."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _key() -> str:
    return (os.environ.get("TRDGO_PARTNER_KEY") or "").strip()


def configured() -> bool:
    return bool(_key())


def sso_url() -> str:
    return (os.environ.get("TRDGO_URL") or DEFAULT_URL).strip()


def phone_of(client) -> str:
    """The phone with its country code ("+971..."), or "" when it has none: then only the e-mail is sent."""
    raw = "".join(ch for ch in (client.phone or "") if ch.isdigit() or ch == "+")
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    digits = raw.lstrip("+")
    return "+" + digits if raw.startswith("+") and 7 <= len(digits) <= 15 else ""


def body_for(client) -> dict:
    user = client.user
    body = {"email": user.email or "", "name": (user.get_full_name() or user.username)[:120], "create": True}
    phone = phone_of(client)
    if phone:
        body["phone"] = phone
    return {k: v for k, v in body.items() if v not in ("", None)}


def call(body: dict, timeout: int = 20) -> dict:
    if not configured():
        raise TrdgoError(0, "TRDGO is not switched on yet.")
    request = urllib.request.Request(sso_url(), data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + _key(), "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            status, raw = answer.status, answer.read()
    except urllib.error.HTTPError as err:
        status, raw = err.code, err.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        raise TrdgoError(0, "TRDGO could not be reached. Please try again in a moment.") from None
    try:
        out = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        out = {}
    if status >= 400 or not isinstance(out, dict):
        raise TrdgoError(status, f"TRDGO answered {status}.")
    return out


def link_for(client) -> str:
    """A fresh single-use sign-in link for this client. Only an https link is accepted."""
    url = str(call(body_for(client)).get("url") or "")
    if not url.startswith("https://"):
        raise TrdgoError(0, "TRDGO did not give a link.")
    return url
