"""X-Link payment links (one shop per currency). Written from the public documentation at docs.x-link.asia.

Only deposits by payment link are built. The shop id, API key and payment method id for each currency come from .env and are never
logged, printed or put in an error message.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from core.breaker import Breaker

URL_KEYS = ("payment_url", "url", "link", "payment_link", "redirect_url", "checkout_url", "pay_url")
ID_KEYS = ("operation_id", "id", "session_id", "payment_link_id")


class XLinkError(Exception):
    """X-Link refused the call or answered in a way we cannot use. The text is safe to show to staff."""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def configured(currency: str) -> bool:
    return bool(_env("XLINK_BASE_URL").startswith("https://") and _env(f"XLINK_SHOP_ID_{currency}").isdigit() and _env(f"XLINK_API_KEY_{currency}") and _env(f"XLINK_METHOD_ID_{currency}"))


BREAKER = Breaker("X-Link")


def _post_json(url: str, key: str, body: dict, timeout: int = 25) -> dict:
    BREAKER.check(XLinkError, "X-Link")
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"X-API-KEY": key, "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "stg-crm"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            out = json.loads(answer.read().decode() or "{}")
        BREAKER.good()
        return out
    except urllib.error.HTTPError as exc:
        BREAKER.bad() if exc.code >= 500 else BREAKER.good()
        try:
            detail = json.loads(exc.read().decode()).get("detail")
        except (ValueError, AttributeError):
            detail = None
        raise XLinkError(f"X-Link refused the request (HTTP {exc.code}){': ' + str(detail)[:120] if detail else ''}.") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        BREAKER.bad()
        raise XLinkError("X-Link could not be reached. Nothing was changed; try again.") from None


def _find(data, keys):
    """The first value under one of these names, looking inside a nested 'data' too."""
    if isinstance(data, dict):
        for k in keys:
            if data.get(k):
                return data[k]
        for inner in data.values():
            if isinstance(inner, dict):
                found = _find(inner, keys)
                if found:
                    return found
    return None


def create_payment_link(currency: str, *, amount: str, operation_number: str, payer_id: str, metadata: dict | None = None,
                        callback_url: str = "", return_url: str = "", post=None) -> dict:
    """Make a deposit payment link for one currency's shop. Returns {"url": ..., "id": ..., "raw_keys": [...]}. `post` is replaced in tests."""
    if not configured(currency):
        raise XLinkError(f"X-Link is not set up for {currency}: add the shop id, API key and payment method id to .env.")
    body = {"shop_id": int(_env(f"XLINK_SHOP_ID_{currency}")), "payment_method_type_id": _env(f"XLINK_METHOD_ID_{currency}"), "operation_type": "PAYIN",
            "operation_number": operation_number, "payer_id": payer_id, "amount": amount, "currency": currency}
    if callback_url.startswith("https://"):
        body["callback_url"] = callback_url
    if return_url.startswith(("https://", "http://")):
        body["return_url"] = return_url
    if metadata:
        body["metadata"] = metadata
    answer = (post or _post_json)(_env("XLINK_BASE_URL").rstrip("/") + "/public/payment-links", _env(f"XLINK_API_KEY_{currency}"), body)
    url = _find(answer, URL_KEYS)
    if not isinstance(url, str) or not url.startswith("https://"):
        raise XLinkError("X-Link did not give a payment page.")
    return {"url": url, "id": str(_find(answer, ID_KEYS) or "")[:60], "raw_keys": sorted(answer.keys()) if isinstance(answer, dict) else []}
