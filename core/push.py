"""Web Push for incoming calls: lets a client who closed the CRM get a "<broker> is calling" notification.

Free, no outside account: the keys are made here (manage.py make_vapid_keys) and live in .env. The message goes through the
browser maker's own push service (Google, Mozilla, Apple), encrypted so only the person's browser can read it.
"""

from __future__ import annotations

import json
import logging
import os

from django.conf import settings
from django.utils import timezone

log = logging.getLogger(__name__)
MIN_GAP_SECONDS = 8           # at most one notification per device in this time (the call window repeats it every 9 s while waiting)


def public_key() -> str:
    return os.environ.get("CRM_VAPID_PUBLIC_KEY", "").strip()


def _private_key() -> str:
    return os.environ.get("CRM_VAPID_PRIVATE_KEY", "").strip()


def _subject() -> str:
    """Who is sending (a web address, as the push services ask). Never a person's email."""
    given = os.environ.get("CRM_VAPID_SUBJECT", "").strip()
    if given:
        return given
    for origin in getattr(settings, "CSRF_TRUSTED_ORIGINS", []):
        if origin.startswith("https://"):
            return origin
    return "https://localhost"


def push_enabled() -> bool:
    """On only when both keys are in .env and the library is installed."""
    if not (public_key() and _private_key()):
        return False
    try:
        import pywebpush  # noqa: F401
    except ImportError:
        return False
    return True


def _payload(caller_name: str) -> str:
    return json.dumps({"title": f"{caller_name} is calling", "body": "Tap to open the app and answer.", "url": "/client/?incoming=1"})


def _send_one(sub, payload: str):
    """Send to one device. Returns (ok, status code or None, short reason from the push service). Never raises."""
    from pywebpush import WebPushException, webpush
    try:
        webpush(
            subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
            data=payload,
            vapid_private_key=_private_key(),
            vapid_claims={"sub": _subject()},
            ttl=60,                                      # a call is worthless after a minute
            headers={"Urgency": "high"},
            timeout=8,
        )
        return True, 201, ""
    except WebPushException as exc:
        resp = getattr(exc, "response", None)
        return False, getattr(resp, "status_code", None), str(getattr(resp, "text", "") or "")[:150]
    except Exception as exc:                             # network trouble must never break the call window
        return False, None, type(exc).__name__


def send_call_push(user, caller_name: str) -> int:
    """Notify every device of this user. Returns how many were reached. Dead subscriptions are removed."""
    if not push_enabled():
        return 0
    from .models import PushSubscription

    payload = _payload(caller_name)
    sent = 0
    now = timezone.now()
    for sub in PushSubscription.objects.filter(user=user):
        if sub.last_sent and (now - sub.last_sent).total_seconds() < MIN_GAP_SECONDS:
            sent += 1                                    # one went out a moment ago; it is still on their screen
            continue
        ok, code, why = _send_one(sub, payload)
        if ok:
            sub.last_sent = now
            sub.save(update_fields=["last_sent"])
            sent += 1
        elif code in (404, 410):                         # the person removed the permission or the browser: forget this device
            sub.delete()
        else:
            log.warning("call push failed (%s %s)", code or "error", why)
    return sent
