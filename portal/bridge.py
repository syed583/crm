"""The trade bridge (TFB Trade Processor), read only.

The CRM signs in with the login in .env and after that only asks for things: everything it sends once signed in is a GET request, so it cannot
place an order or change a setting on the bridge. The calls are those of the TP API reference (4.14-10, see docs/tp-api.md); the data itself is read
by portal/tp_api.py. check() signs in and shows what the bridge answers (names of the fields only, never a value), the bridge's own platform names,
and whether a signed-in user is given its list of calls. The password and the sign-in token are never shown, logged or saved.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
from datetime import time, timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.shortcuts import render
from django.utils import timezone

from clients.models import log
from core.decorators import money_role_required
from mt5.abook import split
from mt5.manager_service import ManagerServiceError, get_manager_service
from portal.tradecosts import MAX_DAYS, _day, _ts

LOGIN_PATH = "/api/Auth/Login"       # POST {"username", "password"}; the reply holds "jwt", good for 10 minutes
SPEC_PATH = "/swagger/v1/swagger.json"
PLATFORMS_PATH = "/api/Common/GetPlatforms"
# calls without parameters, asked once after signing in, each as GET /api/<name>
LOOK_FOR = ("Common/GetPlatforms", "Common/GetVersions")
TIMEOUT = 15
MAX_BYTES = 5_000_000
WAIT_SECONDS = 30                    # between two presses of the button, so a wrong password is not tried again and again
LOCK_KEY = "bridge-check-lock"
PLATFORM_TYPES = {0: "MT5", 1: "MT4", 2: "FIX-API", 3: "EXT", 4: "MT5 coverage", 5: "FIX-API TypeO", 6: "FIX-API TypeX"}
_PLAIN_NAME = re.compile(r"^[A-Za-z_$][A-Za-z0-9_\-]{0,40}$")


class BridgeError(Exception):
    """Something to tell the person, in plain words."""


def missing_settings() -> list[str]:
    return [name for name in ("TP_API_URL", "TP_USERNAME", "TP_PASSWORD") if not getattr(settings, name, "")]


def _address(path: str) -> str:
    base = settings.TP_API_URL.strip().rstrip("/")
    parts = urlsplit(base)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1")):
        raise BridgeError("The bridge address (TP_API_URL) must start with https, so the password is never sent in the open.")
    return base + path


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The sign-in token must never follow the bridge to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


def _send(url: str, *, data: bytes | None = None, token: str = "", max_bytes: int = MAX_BYTES) -> tuple[int, bytes]:
    headers = {"Accept": "application/json", "User-Agent": "crm-bridge-check/1.0"}       # the bridge's front door refuses Python's own name
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method="GET" if data is None else "POST")
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=TIMEOUT) as answer:
            body = answer.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise BridgeError("The bridge's reply was too large to read in one go. Ask for fewer days.")
            return answer.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        raise BridgeError("The bridge could not be reached. Nothing was changed; try again.") from None


def _json(body: bytes):
    try:
        return json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None


def _field_names(value, prefix: str = "") -> list[str]:
    """Names of the fields in a reply, such as data.accessToken. Never their values."""
    names = []
    if isinstance(value, dict):
        for key, inner in value.items():
            name = prefix + (key if _PLAIN_NAME.match(str(key)) else "(other)")
            names.append(name)
            names += _field_names(inner, name + ".")
    elif isinstance(value, list) and value:
        names += _field_names(value[0], prefix.rstrip(".") + "[].")
    return list(dict.fromkeys(names))[:60]


def _find_token(reply) -> str:
    found = []

    def walk(value):
        if isinstance(value, dict):
            for key, inner in value.items():
                name = str(key).lower()
                if isinstance(inner, str) and len(inner) >= 16 and ("token" in name or name == "jwt") and "refresh" not in name:
                    found.append((0 if "access" in name else 1, inner))
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(reply)
    token = min(found, key=lambda f: f[0])[1] if found else ""
    if not token and isinstance(reply, str) and len(reply) >= 16:
        token = reply
    return token if token.isascii() and token.isprintable() and " " not in token else ""


def _sign_in() -> tuple[str, list[str]]:
    """The one request that is not a GET."""
    data = json.dumps({"username": settings.TP_USERNAME, "password": settings.TP_PASSWORD}).encode()
    status, body = _send(_address(LOGIN_PATH), data=data)
    if status in (400, 401, 403):
        raise BridgeError(f"The bridge refused the sign-in (HTTP {status}). Check TP_USERNAME and TP_PASSWORD in .env.")
    if status != 200:
        raise BridgeError(f"The bridge answered the sign-in with HTTP {status}.")
    reply = _json(body)
    if reply is None:
        reply = body.decode("utf-8", "replace").strip()
    return _find_token(reply), _field_names(reply)


def _calls_in(spec: dict) -> list[str]:
    calls = []
    for path, methods in (spec.get("paths") or {}).items():
        for method, about in (methods or {}).items():
            if method in ("get", "post", "put", "patch", "delete"):
                names = [p.get("name", "") for p in (about or {}).get("parameters", []) if isinstance(p, dict)]
                calls.append(f"{method.upper()} {path}" + (f"  ({', '.join(filter(None, names))})" if names else ""))
    return calls


def check() -> dict:
    """Sign in once and see what the bridge offers. Never raises: the problem is in "message"."""
    result = {"signed_in": False, "message": "", "fields": [], "calls": [], "found": [], "spec": None, "platforms": []}
    missing = missing_settings()
    if missing:
        result["message"] = f"Put {', '.join(missing)} in .env first."
        return result
    try:
        token, result["fields"] = _sign_in()
        if not token:
            result["message"] = "The bridge answered the sign-in, but gave no token the CRM recognises."
            return result
        result["signed_in"] = True
        status, body = _send(_address(SPEC_PATH), token=token)
        spec = _json(body) if status == 200 else None
        if isinstance(spec, dict) and spec.get("paths"):
            result["spec"], result["calls"] = spec, _calls_in(spec)
        for name in LOOK_FOR:
            status, body = _send(_address(f"/api/{name}"), token=token)
            if status != 404:
                result["found"].append(f"GET /api/{name} -> {status}")
            if f"/api/{name}" == PLATFORMS_PATH and status == 200 and isinstance(_json(body), list):
                result["platforms"] = [f"{p.get('Name')} ({PLATFORM_TYPES.get(p.get('Type'), 'type ' + str(p.get('Type')))})" for p in _json(body) if isinstance(p, dict)]
    except BridgeError as exc:
        result["message"] = str(exc)
    return result


def report_text(result: dict) -> str:
    """What to send for the next step. Holds no password, token or account data."""
    lines = ["Bridge check", f"Signed in: {'yes' if result['signed_in'] else 'no'}"]
    if result["message"]:
        lines.append(f"Problem: {result['message']}")
    lines.append("Fields in the sign-in reply: " + (", ".join(result["fields"]) or "none"))
    if result["signed_in"]:
        lines.append(f"List of calls from the bridge: {len(result['calls'])} calls" if result["calls"] else "List of calls from the bridge: not given")
        lines += [f"  {c}" for c in result["calls"]]
        lines.append("Calls that answered:" + ("" if result["found"] else " none"))
        lines += [f"  {f}" for f in result["found"]]
        lines.append("Platforms on the bridge: " + (", ".join(result["platforms"]) or "none given"))
        if result["platforms"] and settings.TP_PLATFORM_NAME and not any(p.startswith(settings.TP_PLATFORM_NAME + " (") for p in result["platforms"]):
            lines.append(f"Problem: TP_PLATFORM_NAME is '{settings.TP_PLATFORM_NAME}', which is not one of these. Use a name from the list.")
    return "\n".join(lines)


def a_book(start, end) -> dict:
    """The A-book / B-book split of the real USD accounts for these dates, kept for five minutes, or {"error": text}."""
    from clients.views_staff import _is_real, _mt5_users_rows
    key = f"bridge.abook.{start}.{end}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        real = [r for r in _mt5_users_rows()["rows"] if _is_real(r)]
        logins = {r["login"] for r in real if r["currency"] == "USD"}          # cent and other-currency accounts cannot be added to dollars
        with get_manager_service() as svc:
            deals = svc.deals_in_group("*", _ts(start, time.min), _ts(end, time.max), strict=True)
    except ManagerServiceError as exc:
        return {"error": str(exc)}
    out = split(deals, logins, {r["login"]: r["book"] for r in real}, {r["login"]: r["group"] for r in real})
    out["accounts"], out["left_out"] = len(logins), len(real) - len(logins)
    cache.set(key, out, 300)
    return out


def _dates(request):
    end = _day(request.GET.get("to")) or timezone.localdate()
    start = _day(request.GET.get("from")) or end - timedelta(days=6)
    start, end = min(start, end), max(start, end)
    return max(start, end - timedelta(days=MAX_DAYS - 1)), end


@money_role_required
def bridge_status(request):
    """A-book figures from MT5, and whether the bridge is connected. Nothing is sent to the bridge until the button is pressed."""
    result, wait = None, False
    if request.method == "POST":
        if cache.add(LOCK_KEY, 1, WAIT_SECONDS):
            result = check()
            log("bridge_checked", actor=request.user, request=request, detail=("signed in" if result["signed_in"] else result["message"])[:250])
        else:
            wait = True
    start, end = _dates(request)
    return render(request, "portal/bridge.html", {
        "figures": a_book(start, end), "start": start, "end": end,
        "url": settings.TP_API_URL, "username": settings.TP_USERNAME, "platform": settings.TP_PLATFORM_NAME, "has_password": bool(settings.TP_PASSWORD),
        "missing": missing_settings(), "result": result, "report": report_text(result) if result else "", "wait": wait, "wait_seconds": WAIT_SECONDS})
