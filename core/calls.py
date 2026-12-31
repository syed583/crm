"""Voice calls: an agent calls a client inside the CRM, browser to browser (WebRTC, PeerJS cloud for the set-up only).

No audio passes through this server. The server only decides who may call, gives the caller name and the client's call address,
and writes who called whom to the audit log. Nothing is stored (no model, no migration).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.staticfiles import finders
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.html import strip_tags
from django.views.decorators.http import require_GET, require_POST

from clients.models import Client, log

from .decorators import role_required
from . import push
from .models import ROLE_OWNER, ROLES, PushSubscription, Setting

DEFAULT_CALLER_NAME = "STG Markets"
# what the agent's call window may report back after a call (written to the audit log)
OUTCOMES = {"connected", "offline", "no_answer", "declined", "busy", "cancelled", "failed", "screen_shared"}


def peer_id(user_id: int) -> str:
    """The client's call address. Fixed for a user (nothing to store), but not guessable: the public PeerJS server has no accounts,
    so a plain "crm-user-" + number would let anyone take that address or call that person."""
    uid = int(user_id)
    mac = hmac.new(settings.SECRET_KEY.encode(), f"crm-voice-call:v1:{uid}".encode(), hashlib.sha256).hexdigest()[:20]
    return f"crm-user-{uid}-{mac}"


def ice_servers(user_id: int) -> list:
    """Relay (TURN) servers for the audio, from .env. Empty when none is set up: then only direct connections work.

    CRM_TURN_URLS        comma list, e.g. turn:turn.example.com:3478?transport=udp,turn:turn.example.com:3478?transport=tcp
    CRM_TURN_SECRET      the shared secret of a coturn server (use-auth-secret): each user gets a login that expires in a day
    CRM_TURN_USERNAME / CRM_TURN_CREDENTIAL   instead, one fixed login (any TURN provider)
    The secret itself never leaves the server."""
    urls = [u.strip() for u in os.environ.get("CRM_TURN_URLS", "").split(",") if u.strip()]
    if not urls:
        return []
    secret = os.environ.get("CRM_TURN_SECRET", "").strip()
    if secret:
        username = f"{int(time.time()) + 86400}:{int(user_id)}"
        credential = base64.b64encode(hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()).decode()
        return [{"urls": urls, "username": username, "credential": credential}]
    username, credential = os.environ.get("CRM_TURN_USERNAME", "").strip(), os.environ.get("CRM_TURN_CREDENTIAL", "").strip()
    if username and credential:
        return [{"urls": urls, "username": username, "credential": credential}]
    return []


def ice_json(user_id: int) -> str:
    """The relay list as text for a page attribute ("" when there is none)."""
    servers = ice_servers(user_id)
    return json.dumps(servers) if servers else ""


def caller_name() -> str:
    """The broker name the client sees on the ring screen. Owner can change it in Settings > General."""
    return (Setting.get("call_caller_name") or "").strip()[:60] or DEFAULT_CALLER_NAME


def calls_enabled() -> bool:
    return Setting.get("calls_enabled") != "0"


def _refusal(client: Client) -> str:
    if client.user.is_staff:
        return "That is a staff login, not a client."
    if not client.user.is_active:
        return "This client's login is blocked, so the app cannot be open."
    return ""


@role_required(*ROLES)
def call_panel(request, client_id: int):
    """The small call window an agent gets when pressing Call next to a client."""
    client = Client.objects.select_related("user").filter(pk=client_id).first()
    if client is None:
        raise Http404("No such client")
    blocked = "" if calls_enabled() else "Voice calls are switched off in Settings."
    blocked = blocked or _refusal(client)
    return render(request, "core/call_panel.html", {"client": client, "blocked": blocked, "caller_name": caller_name(), "ice_json": ice_json(request.user.pk)})


@role_required(*ROLES)
@require_POST
def call_start(request):
    """Asked just before a call: returns the client's call address and the caller name, and writes the call to the audit log."""
    if not calls_enabled():
        return JsonResponse({"ok": False, "message": "Voice calls are switched off in Settings."}, status=400)
    try:
        client = Client.objects.select_related("user").filter(pk=int(request.POST.get("client_id", ""))).first()
    except ValueError:
        client = None
    if client is None:
        return JsonResponse({"ok": False, "message": "Unknown client."}, status=404)
    why = _refusal(client)
    if why:
        return JsonResponse({"ok": False, "message": why}, status=400)
    log("voice_call_started", actor=request.user, client=client, request=request, detail=f"to client {client.pk}")
    return JsonResponse({"ok": True, "peerId": peer_id(client.user_id), "callerName": caller_name(), "clientName": client.full_name or client.user.username})


@role_required(*ROLES)
@require_POST
def call_log(request):
    """The call window reports how the call ended, so the client's history shows it."""
    outcome = request.POST.get("outcome", "")
    try:
        client = Client.objects.filter(pk=int(request.POST.get("client_id", ""))).first()
        seconds = max(0, min(int(request.POST.get("seconds", "0") or 0), 86400))
    except ValueError:
        client, seconds = None, 0
    if client is None or outcome not in OUTCOMES:
        return JsonResponse({"ok": False}, status=400)
    log(f"voice_call_{outcome}", actor=request.user, client=client, request=request, detail=f"{seconds} s" if outcome in ("connected", "screen_shared") else "")
    return JsonResponse({"ok": True})


@role_required(ROLE_OWNER)
@require_POST
def call_settings(request):
    """Settings > General > Voice calls: the caller name and the on/off switch."""
    name = request.POST.get("call_caller_name", "").strip()
    if len(name) > 60:
        messages.error(request, "The caller name can be at most 60 characters. Nothing was saved.")
        return redirect("settings_general")
    Setting.set("call_caller_name", name)               # empty means the default name
    Setting.set("calls_enabled", "1" if request.POST.get("calls_enabled") else "0")
    log("settings_changed", actor=request.user, request=request, detail="call_caller_name, calls_enabled")
    messages.success(request, "Voice call settings saved.")
    return redirect("settings_general")


# ---- Call notifications while the CRM is closed (Web Push) ----

@role_required(*ROLES)
@require_POST
def call_notify(request):
    """The agent's window found the client offline: send a "<name> is calling" notification to their devices."""
    if not calls_enabled():
        return JsonResponse({"ok": False, "sent": 0}, status=400)
    try:
        client = Client.objects.select_related("user").filter(pk=int(request.POST.get("client_id", ""))).first()
    except ValueError:
        client = None
    if client is None or _refusal(client):
        return JsonResponse({"ok": False, "sent": 0}, status=404 if client is None else 400)
    sent = push.send_call_push(client.user, caller_name())
    if not request.POST.get("again"):                       # the window repeats the notification so it keeps "ringing"; log the call once
        log("voice_call_push", actor=request.user, client=client, request=request, detail=f"{sent} device(s)")
    return JsonResponse({"ok": True, "sent": sent, "enabled": push.push_enabled()})


def _client_only(request):
    """Only a signed-in client may set up notifications for themselves."""
    user = request.user
    return user.is_authenticated and not user.is_staff and getattr(user, "client", None) is not None


@login_required
@require_GET
def push_key(request):
    on = _client_only(request) and calls_enabled() and push.push_enabled()
    return JsonResponse({"enabled": bool(on), "publicKey": push.public_key() if on else ""})


@login_required
@require_POST
def push_subscribe(request):
    """The client's browser agreed to notifications: remember its push address (this device, this user)."""
    if not _client_only(request) or not push.push_enabled():
        return JsonResponse({"ok": False}, status=400)
    try:
        data = json.loads(request.body or b"{}")
        endpoint, keys = str(data["endpoint"]), data["keys"]
        p256dh, auth = str(keys["p256dh"]), str(keys["auth"])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"ok": False}, status=400)
    if not endpoint.startswith("https://") or len(endpoint) > 700 or not (20 < len(p256dh) <= 200) or not (8 < len(auth) <= 100):
        return JsonResponse({"ok": False}, status=400)
    PushSubscription.objects.update_or_create(
        endpoint=endpoint, defaults={"user": request.user, "p256dh": p256dh, "auth": auth, "user_agent": request.META.get("HTTP_USER_AGENT", "")[:200]})
    return JsonResponse({"ok": True})


@login_required
@require_POST
def push_unsubscribe(request):
    """Turned off by the person, or they logged out on this device."""
    try:
        endpoint = str(json.loads(request.body or b"{}")["endpoint"])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"ok": False}, status=400)
    PushSubscription.objects.filter(user=request.user, endpoint=endpoint).delete()
    return JsonResponse({"ok": True})


@require_GET
def call_sw(request):
    """The service worker must be served from the site root to cover every page. It only shows the notification; it caches nothing."""
    path = finders.find("js/call_sw.js")
    if not path:
        raise Http404("missing")
    with open(path, encoding="utf-8") as fh:
        response = HttpResponse(fh.read(), content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response


@require_GET
def call_manifest(request):
    """Lets the client add the CRM to the phone's home screen (iPhone only allows notifications to an app added that way)."""
    name = strip_tags(Setting.get("company_name") or "CRM")[:40]
    data = {
        "name": name, "short_name": name[:12], "start_url": "/client/", "scope": "/", "display": "standalone",
        "background_color": "#0b1d3f", "theme_color": "#0b1d3f",
        "icons": [{"src": "/static/img/stg-mark.png", "sizes": "256x256", "type": "image/png", "purpose": "any"}],
    }
    return HttpResponse(json.dumps(data), content_type="application/manifest+json")
