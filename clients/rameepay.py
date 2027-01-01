"""RameePay merchant API, V2: every request is signed (HMAC-SHA256) and its body encrypted (AES-256-GCM), and every answer is encrypted.

Written from RameePay's own V2 reference (docs/RAMEEPAY_API.md). The agent code and the two 64-character hex keys come from .env
(RAMEEPAY_AGENT_CODE, RAMEEPAY_ENCRYPTION_KEY, RAMEEPAY_SIGNING_KEY) and are never logged, printed or put in an error message.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.request

from core.breaker import Breaker
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

BASE_URL = "https://apis.rameepay.io/v2"
ORDER_ID = re.compile(r"^[A-Za-z0-9]{4,35}$")
STATUS_ID = re.compile(r"^[A-Za-z0-9]{1,45}$")
HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
AGENT = re.compile(r"^[A-Za-z0-9]{8,40}$")

# RameePay's numeric statusCode is what the code branches on; these are the words shown to staff for the ones the owner can act on.
WORDS = {
    1101: "RameePay did not accept the agent code, keys or signature. Copy the agent code, the Encryption Key and the Signing Key again from the RameePay seller portal (APIs page) into .env.",
    1102: "RameePay says this server's clock is out of sync (more than 5 minutes). Set the server's date and time to automatic and try again.",
    1103: "IP not allowed: RameePay has not allowed this server's public address.",
    1104: "RameePay saw the same request twice. Try again.",
    1105: "RameePay could not read the request body.",
    1106: "RameePay could not decrypt the request. Check the Encryption Key.",
    1107: "The RameePay account is inactive. Contact RameePay support.",
    1108: "RameePay says too many requests. Wait a minute and try again.",
    1109: "IP blocked by RameePay: ask RameePay support to unblock this server.",
}


class RameePayError(Exception):
    """RameePay refused the call, or its answer could not be read. The text is safe to show to staff. `code` is RameePay's statusCode when it gave one."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def _key(hex_key: str) -> bytes:
    return bytes.fromhex(hex_key)


def encode(encryption_key: str, obj: dict) -> str:
    """AES-256-GCM with the hex-decoded key, a fresh 12-byte IV each call. Output: base64 of IV + authentication tag (16 bytes) + ciphertext."""
    iv = os.urandom(12)
    sealed = AESGCM(_key(encryption_key)).encrypt(iv, json.dumps(obj, separators=(",", ":")).encode(), None)     # library gives ciphertext + tag
    ciphertext, tag = sealed[:-16], sealed[-16:]
    return base64.b64encode(iv + tag + ciphertext).decode()


def decode(encryption_key: str, text: str) -> dict:
    try:
        raw = base64.b64decode(text)
    except ValueError:
        raise RameePayError("The answer from RameePay could not be read.") from None
    if len(raw) < 28:
        raise RameePayError("The answer from RameePay could not be read.")
    iv, tag, ciphertext = raw[:12], raw[12:28], raw[28:]
    try:
        return json.loads(AESGCM(_key(encryption_key)).decrypt(iv, ciphertext + tag, None))
    except (InvalidTag, ValueError):
        raise RameePayError("The answer from RameePay could not be read. Check the Encryption Key.") from None


def sign(signing_key: str, path: str, agent: str, timestamp: str, nonce: str, payload: str) -> str:
    """hex(HMAC-SHA256(signing key, "POST\\nPATH\\nagent\\ntimestamp\\nnonce\\npayload")). PATH has no /v2 prefix."""
    canonical = "\n".join(["POST", path, agent, timestamp, nonce, payload])
    return hmac.new(_key(signing_key), canonical.encode(), hashlib.sha256).hexdigest()


def verify_webhook(signing_key: str, agent: str, timestamp: str, nonce: str, payload: str, signature: str) -> bool:
    """For a later callback step: the same signature with "WEBHOOK" in front, compared in constant time."""
    canonical = "\n".join(["WEBHOOK", agent, timestamp, nonce, payload])
    expected = hmac.new(_key(signing_key), canonical.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(signature).lower())


def _env() -> tuple[str, str, str]:
    return (os.environ.get("RAMEEPAY_AGENT_CODE", "").strip(), os.environ.get("RAMEEPAY_ENCRYPTION_KEY", "").strip(),
            os.environ.get("RAMEEPAY_SIGNING_KEY", "").strip())


def configured() -> bool:
    """True when the agent code and both 64-character keys are in .env. Nothing is sent to check."""
    agent, enc, sig = _env()
    return bool(AGENT.match(agent)) and bool(HEX64.match(enc)) and bool(HEX64.match(sig))


def _credentials() -> tuple[str, str, str]:
    if not configured():
        raise RameePayError("RameePay is not set up: put the agent code, the Encryption Key and the Signing Key (64 characters each) in .env.")
    return _env()


BREAKER = Breaker("RameePay")


def _post_json(url: str, body: dict, headers: dict | None = None, timeout: int = 25) -> dict:
    BREAKER.check(RameePayError, "RameePay")
    # RameePay is behind Cloudflare, which refuses Python's default "Python-urllib" name with HTTP 403 (error 1010): send our own name
    sent = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "stg-crm", **(headers or {})}
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers=sent)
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


def _words(code, message) -> str:
    return WORDS.get(code) or str(message or "RameePay refused the request.")[:200]


def call(path: str, params: dict | None = None, *, post=None) -> dict:
    """Sign, encrypt and send one call; return the decrypted result. `post(url, body, headers)` is replaced in tests so no network is used."""
    agent, enc, sig = _credentials()
    payload = encode(enc, params if params is not None else {})
    timestamp, nonce = str(int(time.time() * 1000)), secrets.token_hex(16)
    headers = {"x-agent-code": agent, "x-timestamp": timestamp, "x-nonce": nonce, "x-signature": sign(sig, path, agent, timestamp, nonce, payload)}
    answer = (post or _post_json)(BASE_URL.rstrip("/") + path, {"payload": payload}, headers)
    if not isinstance(answer, dict):
        raise RameePayError("RameePay gave an answer the CRM cannot read.")
    if "payload" not in answer:        # a plain refusal before sign-in: bad headers or signature, old timestamp, IP not allowed, ...
        code = answer.get("statusCode")
        raise RameePayError(_words(code, answer.get("message")), code)
    return decode(enc, answer["payload"])


def _need(result: dict) -> dict:
    """Every answer carries statusCode (1000 = success). A refusal becomes an error; the code, not the text, decides."""
    code = result.get("statusCode")
    if result.get("success") is False or (code is not None and code != 1000):
        raise RameePayError(_words(code, result.get("message")), code)
    return result


def generate_order(amount, orderid: str, *, rurl: str = "", note: str = "", post=None) -> dict:
    """Make a collection order (INR). The customer is sent to the returned url. An order id can be used once (statusCode 1301 if reused)."""
    if not ORDER_ID.match(orderid or ""):
        raise RameePayError("The order id must be 4 to 35 letters or digits.")
    if float(amount) <= 0:
        raise RameePayError("The amount must be above zero.")
    params = {"amount": float(amount), "orderid": orderid}
    if rurl:
        params["rurl"] = rurl[:200]
    if note:
        params["note"] = note[:100]
    return _need(call("/order/generate", params, post=post))


def order_status(orderid: str, *, post=None) -> dict:
    """status is PENDING, SUCCESS, SETTLED or FAILED, for orders of the last 60 days."""
    if not ORDER_ID.match(orderid or ""):
        raise RameePayError("The order id must be 4 to 35 letters or digits.")
    return _need(call("/order/status", {"orderid": orderid}, post=post))


def withdraw_to_account(*, name: str, mobile: str, account: str, ifsc: str, amount, orderid: str, note: str = "", account_type: str = "", post=None) -> dict:
    """An IMPS bank payout (INR) from the RameePay wallet (amount plus fee). statusCode 1509: nothing debited, retry with a new order id;
    1510: held as pending, do not retry, wait or check the status."""
    if not re.fullmatch(r"\d{10}", mobile or ""):
        raise RameePayError("The mobile number must be 10 digits.")
    if not re.fullmatch(r"[A-Za-z0-9]{11}", ifsc or ""):
        raise RameePayError("The IFSC code must be 11 letters or digits.")
    if not STATUS_ID.match(orderid or ""):
        raise RameePayError("The payout id must be letters or digits, up to 45.")
    if float(amount) <= 0 or not (name or "").strip() or not (account or "").strip():
        raise RameePayError("Name, account and a positive amount are needed.")
    params = {"name": name[:80], "mobile": mobile, "account": account[:80], "ifsc": ifsc, "amount": float(amount), "orderid": orderid}
    if note:
        params["note"] = note[:20]
    if account_type in ("savings", "current"):
        params["account_type"] = account_type
    return _need(call("/withdrawal/account", params, post=post))


def withdrawal_status(orderid: str, *, post=None) -> dict:
    """PENDING, SUCCESS, FAILED or REFUNDED, for payouts of the last 15 days."""
    if not STATUS_ID.match(orderid or ""):
        raise RameePayError("The payout id must be letters or digits, up to 45.")
    return _need(call("/withdrawal/status", {"orderid": orderid}, post=post))


def balance(*, post=None) -> dict:
    """payout_balance, unsettle_balance and settle_balance. The body is an empty (encrypted) object."""
    return _need(call("/balance", {}, post=post))
