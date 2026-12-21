"""TRD Astro (https://trdastro.com): the astrology page a client opens from the "Astro" box on the home page.

Our server talks to the TRD Astro REST API with a key kept in .env (TRD_ASTRO_KEY, never shown, logged or put on a page); the browser only ever gets a signed,
single-use link for the iframe. Test keys (tk_...) store nothing at TRD Astro and open the page in TEST MODE with demo data; live keys (ak_...) are for real clients.
What is sent: the birth details the client typed in and agreed to share, and the CRM client number as an opaque reference. No password, no MT5 login, no e-mail.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

DEFAULT_URL = "https://trdastro.com/api/v1"
QUALITIES = [("exact", "I know the exact time"), ("minutes_5", "About right (within 5 minutes)"), ("minutes_30", "Roughly (within 30 minutes)"),
             ("hours", "Only the hour or so"), ("unknown", "I do not know the time")]


class AstroError(Exception):
    """An answer the API refused, or no answer at all (status 0). The message is safe to show: it never holds the key."""

    def __init__(self, status: int, code: str, message: str, data: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.data = status, code or "", message or "", data or {}


def base_url() -> str:
    return (os.environ.get("TRD_ASTRO_URL") or DEFAULT_URL).rstrip("/")


def _key() -> str:
    return (os.environ.get("TRD_ASTRO_KEY") or "").strip()


def configured() -> bool:
    return bool(_key())


def mode() -> str:
    """"test" for a tk_ key, "live" for an ak_ key, "" when there is no key."""
    k = _key()
    return "" if not k else ("test" if k.startswith("tk_") else "live")


def call(method: str, path: str, body: dict | None = None, params: dict | None = None, timeout: int = 20) -> dict:
    if not configured():
        raise AstroError(0, "not_configured", "TRD Astro is not switched on yet.")
    url = base_url() + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"X-API-Key": _key(), "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            status, raw = answer.status, answer.read()
    except urllib.error.HTTPError as err:
        status, raw = err.code, err.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        raise AstroError(0, "unreachable", "TRD Astro could not be reached. Please try again in a moment.") from None
    try:
        out = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        out = {}
    if status >= 400:
        raise AstroError(status, str(out.get("error") or "error"), str(out.get("message") or f"TRD Astro answered {status}."), out if isinstance(out, dict) else {})
    return out if isinstance(out, dict) else {"data": out}


def terms() -> dict:
    return call("GET", "/terms-version")


def profile_body(p) -> dict:
    """The "profile" part of POST /users for an AstroProfile."""
    when = datetime.combine(p.birth_date, p.birth_time or datetime.strptime("12:00", "%H:%M").time())
    body = {"name": p.full_name, "name_system": p.name_system or "chaldean", "country": p.place_country or None,
            "birth": {"local": when.strftime("%Y-%m-%dT%H:%M"), "tz": p.place_tz, "lat": p.place_lat, "lon": p.place_lon, "quality": p.time_quality or "exact"}}
    if p.gender:
        body["gender"] = p.gender
    return body


def sync_user(p, version: str = "") -> str:
    """Create the user at TRD Astro (or update it: the same reference gives the same user), accept the Terms they agreed to. Returns the remote user id."""
    out = call("POST", "/users", {"external_ref": f"crm-{p.client_id}", "consent": {"store_profile": True, "store_trade_imports": False}, "profile": profile_body(p)})
    user_id = str(out.get("user_id") or "")
    if not user_id:
        raise AstroError(502, "bad_answer", "TRD Astro did not return a user.")
    if version:
        try:
            call("POST", f"/users/{user_id}/terms-acceptance", {"version": version})
        except AstroError as err:
            if err.code != "terms_version_outdated":
                raise
            call("POST", f"/users/{user_id}/terms-acceptance", {"version": str(err.data.get("current_version") or terms().get("version") or "")})
    p.remote_user_id, p.remote_mode = user_id, mode()
    return user_id


def embed_url(p) -> str:
    """A fresh single-use link for the iframe. A user the sandbox has forgotten (test keys keep nothing for long) or one made with the other kind of key is made again."""
    if not p.remote_user_id or p.remote_mode != mode():
        sync_user(p, p.terms_version)
        p.save(update_fields=["remote_user_id", "remote_mode"])
    try:
        out = call("POST", f"/users/{p.remote_user_id}/embed-link", {"ttl_seconds": 300})
    except AstroError as err:
        if err.status != 404:
            raise
        sync_user(p, p.terms_version)
        p.save(update_fields=["remote_user_id", "remote_mode"])
        out = call("POST", f"/users/{p.remote_user_id}/embed-link", {"ttl_seconds": 300})
    url = str(out.get("url") or "")
    if not url.startswith("https://"):
        raise AstroError(502, "bad_answer", "TRD Astro did not return a page link.")
    return url


def delete_user(p) -> None:
    if p.remote_user_id and configured():
        try:
            call("DELETE", f"/users/{p.remote_user_id}")
        except AstroError as err:
            if err.status != 404:
                raise
