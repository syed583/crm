"""Time-based one-time passwords (RFC 6238) with the standard library only, compatible with Google Authenticator, Authy, 1Password."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _code(secret: str, counter: int, digits: int = 6) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % (10 ** digits)).zfill(digits)


def current_counter(period: int = 30) -> int:
    return int(time.time()) // period


def verify(secret: str, code: str, last_counter: int = 0, window: int = 1) -> int | None:
    """Return the matching counter if the code is valid and newer than last_counter, else None."""
    code = (code or "").strip().replace(" ", "")
    if not code.isdigit():
        return None
    now = current_counter()
    for delta in range(-window, window + 1):
        counter = now + delta
        if counter <= last_counter:
            continue
        if hmac.compare_digest(_code(secret, counter), code):
            return counter
    return None


def otpauth_url(secret: str, account: str, issuer: str) -> str:
    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}&digits=6&period=30"


def qr_svg(data: str) -> str:
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=6, border=2)
    return img.to_string(encoding="unicode")
