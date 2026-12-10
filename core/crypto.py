"""Encrypting sensitive values (bank and wallet details) before they are stored.

The key comes from CRM_FIELD_KEY in .env. Keep a copy of that line with your backups: without it the stored
details cannot be read again. If it is not set, a key is derived from the Django secret key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet() -> Fernet:
    key = os.environ.get("CRM_FIELD_KEY", "").strip()
    if not key:
        key = base64.urlsafe_b64encode(hashlib.sha256(b"crm-field-key:" + settings.SECRET_KEY.encode()).digest()).decode()
    return Fernet(key.encode())


def seal(data: dict) -> str:
    return _fernet().encrypt(json.dumps(data).encode()).decode() if data else ""


def unseal(token: str) -> dict:
    if not token:
        return {}
    try:
        return json.loads(_fernet().decrypt(token.encode()))
    except (InvalidToken, ValueError):
        return {"unreadable": "Cannot be read: the encryption key has changed."}


def sealed_for_session(data: dict) -> dict:
    """One-time passwords waiting to be shown are kept encrypted in the session table, not in plain text."""
    return {"sealed": seal(data)}


def from_session(value) -> dict | None:
    """The other half of sealed_for_session. Plain values (from before) are returned as they are."""
    if not value:
        return None
    if isinstance(value, dict) and "sealed" in value:
        data = unseal(value["sealed"])
        return None if "unreadable" in data else data
    return value
