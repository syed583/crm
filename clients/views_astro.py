"""The client's Astro page: birth details (once, with consent), then the TRD Astro page in an iframe. See clients/astro.py."""

from __future__ import annotations

import datetime
import logging
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib import messages
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import ipcountry

from . import astro
from .decorators import client_required
from .models import AstroProfile, log

log_ = logging.getLogger(__name__)


def _terms() -> dict:
    """{"version", "terms_url", "privacy_url"} (kept for ten minutes so the form does not call the API every time)."""
    got = cache.get("astro.terms")
    if got is None:
        got = astro.terms()
        cache.set("astro.terms", got, 600)
    return got


def _parse(post, client) -> tuple[dict | None, str]:
    """The form as clean values, or (None, what is wrong)."""
    try:
        born = datetime.date.fromisoformat((post.get("birth_date") or "").strip())
    except ValueError:
        return None, "Enter your date of birth."
    if not (datetime.date(1900, 1, 1) <= born <= timezone.localdate()):
        return None, "Enter a real date of birth."
    quality = post.get("time_quality") or "exact"
    if quality not in {q for q, _ in astro.QUALITIES}:
        return None, "Choose how well you know the time of birth."
    at = None
    if quality != "unknown":
        try:
            at = datetime.time.fromisoformat((post.get("birth_time") or "").strip())
        except ValueError:
            return None, "Enter your time of birth, or choose that you do not know it."
    try:
        lat, lon = float(post.get("place_lat")), float(post.get("place_lon"))
    except (TypeError, ValueError):
        return None, "Choose your place of birth from the list, or type its latitude and longitude."
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, "That latitude or longitude is not possible."
    tz = (post.get("place_tz") or "").strip()
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None, "Choose the time zone of your place of birth."
    name = (post.get("place_name") or "").strip()[:120]
    if not name:
        return None, "Enter your place of birth."
    system = post.get("name_system") if post.get("name_system") in ("chaldean", "pythagorean") else "chaldean"
    gender = post.get("gender") if post.get("gender") in ("male", "female") else ""
    country = (post.get("place_country") or "").strip().upper()[:2] or ipcountry.code_of_country(client.country)
    full = (client.user.get_full_name() or client.user.username)[:120]
    return {"full_name": full, "name_system": system, "gender": gender, "birth_date": born, "birth_time": at, "time_quality": quality, "place_name": name,
            "place_country": country if len(country) == 2 else "", "place_lat": round(lat, 4), "place_lon": round(lon, 4), "place_tz": tz}, ""


@client_required
def astro_page(request):
    client = request.client
    if not astro.configured():
        return render(request, "clients/astro.html", {"client": client, "state": "off"})
    profile = AstroProfile.objects.filter(client=client).first()
    editing = request.GET.get("edit") == "1"
    if profile and not editing:
        return render(request, "clients/astro.html", {"client": client, "state": "show", "profile": profile, "test_mode": astro.mode() == "test"})
    terms, problem = {}, ""
    try:
        terms = _terms()
    except astro.AstroError as err:
        problem = err.message
    return render(request, "clients/astro.html", {"client": client, "state": "form", "profile": profile, "terms": terms, "problem": problem, "qualities": astro.QUALITIES,
                                                  "birth_date": profile.birth_date if profile else client.date_of_birth,
                                                  "home_cc": ipcountry.code_of_country(client.country), "full_name": client.user.get_full_name() or client.user.username})


@client_required
@require_POST
def astro_save(request):
    client = request.client
    if not astro.configured():
        return redirect("client_astro")
    values, wrong = _parse(request.POST, client)
    if values is None:
        messages.error(request, wrong)
        return redirect(reverse("client_astro") + "?edit=1")
    if request.POST.get("agree") != "on":
        messages.error(request, "Please tick the box to agree before we send your details to TRD Astro.")
        return redirect(reverse("client_astro") + "?edit=1")
    try:
        terms = _terms()
        profile = AstroProfile.objects.filter(client=client).first() or AstroProfile(client=client)
        for k, v in values.items():
            setattr(profile, k, v)
        profile.consent_at, profile.terms_version = timezone.now(), str(terms.get("version") or "")
        astro.sync_user(profile, profile.terms_version)
    except astro.AstroError as err:
        log_.warning("TRD Astro refused a profile: %s %s", err.status, err.code)
        messages.error(request, f"TRD Astro could not save your details: {err.message}")
        return redirect(reverse("client_astro") + "?edit=1")
    profile.save()
    log("astro_profile_saved", actor=request.user, client=client, request=request, detail=f"mode {astro.mode()}")
    messages.success(request, "Your details are saved. Your chart is opening.")
    return redirect("client_astro")


@client_required
@require_POST
def astro_link(request):
    """A fresh single-use link for the iframe, asked for by the page every time it opens."""
    profile = AstroProfile.objects.filter(client=request.client).first()
    if not profile:
        return JsonResponse({"error": "Add your birth details first."}, status=409)
    try:
        return JsonResponse({"url": astro.embed_url(profile)})
    except astro.AstroError as err:
        log_.warning("TRD Astro would not give a link: %s %s", err.status, err.code)
        return JsonResponse({"error": err.message}, status=502)


@client_required
@require_POST
def astro_delete(request):
    client = request.client
    profile = AstroProfile.objects.filter(client=client).first()
    if profile:
        try:
            astro.delete_user(profile)
        except astro.AstroError as err:
            messages.error(request, f"TRD Astro could not delete your data just now ({err.message}). Nothing was removed; please try again.")
            return redirect("client_astro")
        profile.delete()
        log("astro_profile_deleted", actor=request.user, client=client, request=request)
        messages.success(request, "Your Astro details were deleted here and at TRD Astro.")
    return redirect("client_home")
