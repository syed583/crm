"""Two-factor enforcement, session timeout and the optional staff IP allow-list (PRD 7)."""

from __future__ import annotations

import os
import time

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

EXEMPT_NAMES = {"login", "partner_login", "partner_join", "logout", "register", "twofactor_verify", "lead_capture_api", "gateway_notify", "healthz", "legal_page", "password_reset",
                "password_reset_done", "password_reset_confirm", "password_reset_complete", "partner_invite",
                "settlement_login", "settlement_logout"}


class RequestTimingMiddleware:
    """Times every page and keeps the figures (core/speed.py). It records only the page's route name, the method, the status and the
    milliseconds; no address, no query text, no names. A problem in here never changes the answer."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.perf_counter()
        response = self.get_response(request)
        try:
            if not request.path.startswith("/static/"):
                from . import speed
                match = getattr(request, "resolver_match", None)
                route = (match.url_name if match and match.url_name else "") or "unmatched"
                speed.record(route, request.method, response.status_code, (time.perf_counter() - started) * 1000)
        except Exception:
            pass
        return response


class SecurityHeadersMiddleware:
    """Headers every page carries: what the browser may do with the page, and no stored copy of a signed-in page."""

    POLICY = "camera=(self), microphone=(self), geolocation=(), payment=(), usb=(), interest-cohort=()"     # the camera is for the ID photo, the microphone for voice calls
    CSP = "frame-ancestors 'none'; base-uri 'self'; object-src 'none'"                                   # the parts that need no change to the pages

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.utils.cache import add_never_cache_headers
        response = self.get_response(request)
        response.headers.setdefault("Permissions-Policy", self.POLICY)
        response.headers.setdefault("Content-Security-Policy", self.CSP)
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and "Cache-Control" not in response.headers:
            add_never_cache_headers(response)       # a signed-in page (clients, money, partners) is never kept by the browser or a shared cache
        return response


class TermsMiddleware:
    """A client brought in by the MT5 import has not accepted our agreement yet: they accept it before anything else."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if not user.is_authenticated or user.is_staff:
            return None
        client = getattr(user, "client", None)
        if client is None or not client.imported_from_mt5 or client.terms_accepted_at is not None:
            return None
        match = getattr(request, "resolver_match", None)
        name = match.url_name if match else ""
        if request.path.startswith(("/static/", "/media/")) or name in EXEMPT_NAMES or name == "accept_terms":
            return None
        return redirect("accept_terms")


def is_background(request) -> bool:
    """A request the page makes by itself (a badge or a live number every few seconds), not a page the person opened."""
    return (request.path.endswith(".json") or request.headers.get("Sec-Fetch-Dest") == "empty"
            or request.headers.get("X-Requested-With") == "XMLHttpRequest")


def _needs_verify_json():
    from django.http import JsonResponse
    return JsonResponse({"error": "two-factor verification needed"}, status=401)


class TwoFactorMiddleware:
    """Staff must set up an authenticator; anyone with one enabled must verify once per session.

    The checks run in process_view, after URL resolution, so the page name is known."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not getattr(settings, "CRM_REQUIRE_2FA", True):
            return None
        user = request.user
        if not user.is_authenticated:
            return None
        match = getattr(request, "resolver_match", None)
        name = match.url_name if match else ""
        if request.path.startswith(("/static/", "/admin/login")) or name in EXEMPT_NAMES:
            return None
        tf = getattr(user, "twofactor", None)
        if user.is_staff and (tf is None or not tf.enabled):
            if name != "twofactor_setup":
                if is_background(request):
                    return _needs_verify_json()
                return redirect(reverse("twofactor_setup") + "?required=1")
            return None
        if tf is not None and tf.enabled and not request.session.get("otp_verified"):
            if name != "twofactor_verify":
                if is_background(request):
                    # a background check must not become the page the person is sent to after the code
                    return _needs_verify_json()
                request.session["otp_next"] = request.get_full_path()
                return redirect("twofactor_verify")
        return None


class StaffIPAllowlistMiddleware:
    """CRM_STAFF_IP_ALLOWLIST=1.2.3.4,5.6.7.0/24 restricts staff pages to those addresses. Empty = off."""

    def __init__(self, get_response):
        self.get_response = get_response
        raw = os.environ.get("CRM_STAFF_IP_ALLOWLIST", "")
        import ipaddress
        self.networks = []
        for part in [p.strip() for p in raw.split(",") if p.strip()]:
            try:
                self.networks.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                pass

    def __call__(self, request):
        if self.networks and request.user.is_authenticated and request.user.is_staff:
            import ipaddress
            try:
                ip = ipaddress.ip_address(request.META.get("REMOTE_ADDR", ""))
            except ValueError:
                return HttpResponseForbidden("Staff access is restricted by IP.")
            if not any(ip in n for n in self.networks):
                return HttpResponseForbidden("Staff access is restricted by IP.")
        return self.get_response(request)


class AccessLimitMiddleware:
    """The Owner's per-person limits: a hidden area cannot be opened, a look-only area accepts no changes."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if not (user.is_authenticated and user.is_staff):
            return None
        from .access import AREA_OF_PAGE, level
        match = getattr(request, "resolver_match", None)
        area = AREA_OF_PAGE.get(match.url_name if match else "")
        if area is None:
            return None
        have = level(user, area)
        if have == "full" or (have == "view" and request.method in ("GET", "HEAD", "OPTIONS")):
            return None
        if request.path.endswith(".json"):
            return HttpResponseForbidden("Not allowed")
        messages.error(request, "You can only look at this part, not change it." if have == "view" else "You do not have access to that part.")
        back = request.META.get("HTTP_REFERER", "")
        if have == "view" and url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(back)
        return redirect("dashboard")
