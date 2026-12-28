"""RameePay merchant API: the encrypted request and response, and one function per endpoint.

Written from RameePay's own API reference (docs/RAMEEPAY_API.md). Nothing in the CRM calls it yet. The agent code and the access key
come from .env (RAMEEPAY_AGENT_CODE, RAMEEPAY_ACCESS_KEY) and are never logged, printed or put in an error message.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request

from core.breaker import Breaker
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

BASE_URL = "https://apis.rameepay.io"
ORDER_ID = re.compile(r"^[A-Za-z0-9]{4,35}$")
PAYOUT_ID = re.compile(r"^[A-Za-z0-9]{1,45}$")


class RameePayError(Exception):
    """RameePay refused the call, or its answer could not be read. The text is safe to show to staff."""


def encode(access_key: str, obj: dict) -> str:
    """AES-256-GCM, a fresh 12-byte IV each call. Output: base64 of IV + authentication tag (16 bytes) + ciphertext."""
    iv = os.urandom(12)
    sealed = AESGCM(access_key.encode()).encrypt(iv, json.dumps(obj, separators=(",", ":")).encode(), None)     # library gives ciphertext + tag
    ciphertext, tag = sealed[:-16], sealed[-16:]
    return base64.b64encode(iv + tag + ciphertext).decode()


def decode(access_key: str, text: str) -> dict:
    raw = base64.b64decode(text)
    if len(raw) < 28:
        raise RameePayError("The answer from RameePay could not be read.")
    iv, tag, ciphertext = raw[:12], raw[12:28], raw[28:]
    try:
        return json.loads(AESGCM(access_key.encode()).decrypt(iv, ciphertext + tag, None))
    except (InvalidTag, ValueError):
        raise RameePayError("The answer from RameePay could not be read. Check the access key.") from None


def configured() -> bool:
    """True when the agent code and a 32-character access key are in .env. Nothing is sent to check."""
    return bool(os.environ.get("RAMEEPAY_AGENT_CODE", "").strip()) and len(os.environ.get("RAMEEPAY_ACCESS_KEY", "").strip()) == 32


def _credentials() -> tuple[str, str]:
    agent, key = os.environ.get("RAMEEPAY_AGENT_CODE", "").strip(), os.environ.get("RAMEEPAY_ACCESS_KEY", "").strip()
    if not agent or len(key) != 32:
        raise RameePayError("RameePay is not set up: put the agent code and the 32-character access key in .env.")
    return agent, key


BREAKER = Breaker("RameePay")


def _post_json(url: str, body: dict, timeout: int = 25) -> dict:
    BREAKER.check(RameePayError, "RameePay")
    # RameePay is behind Cloudflare, which refuses Python's default "Python-urllib" name with HTTP 403 (error 1010): send our own name
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "stg-crm"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            out = json.loads(answer.read().decode())
        BREAKER.good()
        return out
    except urllib.error.HTTPError as exc:
        BREAKER.bad() if exc.code >= 500 else BREAKER.good()          # a refusal is an answer; a server error is a failure
        try:
            return json.loads(exc.read().decode())
        except ValueError:
            hint = " The request was blocked before reaching RameePay (their firewall): ask RameePay to allow this server." if exc.code == 403 else ""
            raise RameePayError(f"RameePay answered with an error (HTTP {exc.code}).{hint}") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        BREAKER.bad()
        raise RameePayError("RameePay could not be reached. Nothing was changed; try again.") from None


def call(path: str, params: dict | None = None, *, post=None) -> dict:
    """Send one call and return the decrypted result. `post` is replaced in tests so no network is used."""
    agent, key = _credentials()
    body = {"agentCode": agent}
    if params is not None:
        body["reqData"] = encode(key, params)
    answer = (post or _post_json)(BASE_URL.rstrip("/") + path, body)
    if "data" not in answer:        # a plain, unencrypted refusal: no agent code, or the body could not be decrypted
        raise RameePayError(str(answer.get("message") or "RameePay refused the call.")[:200])
    return decode(key, answer["data"])


def _need(result: dict) -> dict:
    """Most answers carry success/message. A business refusal becomes an error with RameePay's own words."""
    if result.get("success") is False:
        raise RameePayError(str(result.get("message") or "RameePay refused the request.")[:200])
    return result


def generate_order(amount, orderid: str, *, rurl: str = "", note: str = "", upiid: str = "", post=None) -> dict:
    """Make a collection order (INR). The customer is sent to the returned url. The same orderid within 10 minutes gives the same url."""
    if not ORDER_ID.match(orderid or ""):
        raise RameePayError("The order id must be 4 to 35 letters or digits.")
    if float(amount) <= 0:
        raise RameePayError("The amount must be above zero.")
    params = {"amount": float(amount), "orderid": orderid}
    if rurl:
        params["rurl"] = rurl[:200]
    if note:
        params["note"] = note[:100]
    if upiid:
        params["upiid"] = upiid
    return _need(call("/order/generate", params, post=post))


def order_status(orderid: str, *, post=None) -> dict:
    """status is PENDING, SUCCESS, FAILED or SETTLED. A good answer has no success field: status itself is the signal."""
    if not ORDER_ID.match(orderid or ""):
        raise RameePayError("The order id must be 4 to 35 letters or digits.")
    return _need(call("/order/status", {"orderid": orderid}, post=post))


def withdraw_to_account(*, name: str, mobile: str, account: str, ifsc: str, amount, orderid: str, note: str = "", post=None) -> dict:
    """An IMPS bank payout (INR) from the RameePay wallet. The wallet is debited at once; the final result comes later."""
    if not re.fullmatch(r"\d{10}", mobile or ""):
        raise RameePayError("The mobile number must be 10 digits.")
    if not re.fullmatch(r"[A-Za-z0-9]{11}", ifsc or ""):
        raise RameePayError("The IFSC code must be 11 letters or digits.")
    if not PAYOUT_ID.match(orderid or ""):
        raise RameePayError("The payout id must be letters or digits, up to 45.")
    if float(amount) <= 0 or not (name or "").strip() or not (account or "").strip():
        raise RameePayError("Name, account and a positive amount are needed.")
    params = {"name": name[:80], "mobile": mobile, "account": account[:80], "ifsc": ifsc, "amount": float(amount), "orderid": orderid}
    if note:
        params["note"] = note[:20]
    return _need(call("/withdrawal/account", params, post=post))


def withdrawal_status(orderid: str, *, post=None) -> dict:
    """PENDING, SUCCESS, FAILED or REFUNDED, for payouts of the last 15 days."""
    return _need(call("/withdrawal/status", {"orderid": orderid}, post=post))


def verify_account(*, name: str, mobile: str, account: str, ifsc: str, orderid: str, post=None) -> dict:
    """Penny-drop check of a bank account. Each success costs the account's verification fee from the RameePay wallet."""
    return _need(call("/account/verification", {"name": name[:80], "mobile": mobile, "account": account[:80], "ifsc": ifsc, "orderid": orderid}, post=post))


def balance(*, post=None) -> dict:
    """payout_balance, unsettle_balance and settle_balance. The only call without a request body."""
    return _need(call("/balance", None, post=post))
