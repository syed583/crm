"""Two-factor setup and verification, tenant settings, staff users and roles."""

from core.parsing import safe_int
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from clients.models import log

from . import totp
from .access import AREAS, LEVELS, levels
from .decorators import role_required
from .models import ROLE_COMPLIANCE, ROLE_OWNER, ROLES, Setting, StaffAccess, TwoFactor, ensure_roles, user_roles

User = get_user_model()


@login_required
def twofactor_setup(request):
    tf, _ = TwoFactor.objects.get_or_create(user=request.user, defaults={"secret": totp.new_secret()})
    if request.method == "POST" and request.POST.get("reset") and tf.enabled:
        if not request.session.get("otp_verified"):
            return redirect("twofactor_verify")
        tf.secret, tf.confirmed_at, tf.last_used_counter = totp.new_secret(), None, 0
        tf.save()
        return redirect("twofactor_setup")
    if tf.enabled and request.method == "GET":
        return render(request, "core/twofactor_setup.html", {"tf": tf, "already": True})
    if request.method == "POST":
        counter = totp.verify(tf.secret, request.POST.get("code", ""))
        if counter is None:
            messages.error(request, "That code did not match. Check the clock on your phone and try again.")
        else:
            tf.confirmed_at, tf.last_used_counter = timezone.now(), counter
            tf.save()
            request.session["otp_verified"] = True
            log("twofactor_enabled", actor=request.user, client=getattr(request.user, "client", None), request=request)
            messages.success(request, "Two-factor authentication is on.")
            return redirect(request.session.pop("otp_next", None) or "post_login")
    issuer = Setting.get("company_name") or "Forex CRM"
    url = totp.otpauth_url(tf.secret, request.user.username, issuer)
    return render(request, "core/twofactor_setup.html", {
        "tf": tf, "secret": tf.secret, "qr": totp.qr_svg(url), "required": request.GET.get("required") or request.user.is_staff,
    })


@login_required
def twofactor_verify(request):
    tf = getattr(request.user, "twofactor", None)
    if tf is None or not tf.enabled:
        return redirect("twofactor_setup")
    if request.method == "POST":
        from . import lockout
        who = f"u:{request.user.pk}"
        if lockout.count("otp", who=who) >= lockout.OTP_TRIES:
            messages.error(request, "Too many wrong codes. Please wait 15 minutes.")
            return redirect("twofactor_verify")
        counter = totp.verify(tf.secret, request.POST.get("code", ""), last_counter=tf.last_used_counter)
        if counter is None:
            lockout.record("otp", who, lockout.address_of(request))
            log("twofactor_failed", actor=request.user, request=request)
            messages.error(request, "Wrong or already used code.")
        else:
            tf.last_used_counter = counter
            tf.save(update_fields=["last_used_counter"])
            lockout.clear(who, kinds=("otp",))
            request.session["otp_verified"] = True
            return redirect(request.session.pop("otp_next", None) or "post_login")
    return render(request, "core/twofactor_verify.html")


@role_required(ROLE_OWNER)
def settings_general(request):
    keys = ["company_name", "legal_name", "legal_registration", "legal_address", "legal_regulator", "legal_licence", "brand_colour", "logo_url", "support_email", "support_phone", "lead_api_key", "kyc_retention_years", "kyc_expiry_alert_days", "webterminal_url", "copy_settle_days", "auto_jobs_minutes", "auto_account_mapping", "auto_account_leverage", "demo_cleanup"]
    if request.method == "POST":
        url = request.POST.get("webterminal_url", "").strip()
        if url and not url.lower().startswith("https://"):
            messages.error(request, "The web terminal address must start with https://. Nothing was saved.")
            return redirect("settings_general")
        for k in keys:
            Setting.set(k, request.POST.get(k, "").strip())
        log("settings_changed", actor=request.user, request=request, detail=", ".join(keys))
        messages.success(request, "Settings saved.")
        return redirect("settings_general")
    vals = Setting.all_values()
    from clients.models import openable_mappings
    from mt5.models import LeverageOption
    from clients import demo_cleanup
    return render(request, "core/settings.html", {"demo_modes": demo_cleanup.MODES, "demo_mode": demo_cleanup.mode(), "vals": vals, "keys": keys, "auto_types": openable_mappings("live"), "auto_leverages": LeverageOption.objects.filter(active=True)})


@role_required(ROLE_OWNER)
def staff_users(request):
    ensure_roles()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            username = request.POST.get("username", "").strip()
            email = request.POST.get("email", "").strip()
            if not username or User.objects.filter(username=username).exists():
                messages.error(request, "Choose a username that is not in use.")
            else:
                import secrets
                temp = secrets.token_urlsafe(10)
                u = User.objects.create_user(username=username, email=email, password=temp, is_staff=True,
                                             first_name=request.POST.get("first_name", ""), last_name=request.POST.get("last_name", ""))
                u.groups.add(Group.objects.get(name=request.POST.get("role", "Sales")))
                log("staff_created", actor=request.user, request=request, detail=f"{username} as {request.POST.get('role')}")
                request.session["new_staff_password"] = {"username": username, "password": temp}
                messages.success(request, f"Staff user {username} created. The temporary password is shown once below.")
        elif action == "roles":
            u = get_object_or_404(User, pk=safe_int(request.POST.get("user_id"), 0), is_staff=True)
            wanted = set(request.POST.getlist("roles")) & set(ROLES)
            u.groups.set(Group.objects.filter(name__in=wanted))
            u.is_active = request.POST.get("active") == "on"
            u.save(update_fields=["is_active"])
            log("staff_roles_changed", actor=request.user, request=request, detail=f"{u.username}: {', '.join(sorted(wanted))}, active={u.is_active}")
            messages.success(request, f"Roles for {u.username} saved.")
        elif action == "limits":
            u = get_object_or_404(User, pk=safe_int(request.POST.get("user_id"), 0), is_staff=True)
            chosen = {key: request.POST.get(f"area_{key}") for key, *_ in AREAS}
            limits = {key: v for key, v in chosen.items() if v in ("view", "none")}
            StaffAccess.objects.update_or_create(user=u, defaults={"limits": limits})
            log("staff_limits_changed", actor=request.user, request=request,
                detail=f"{u.username}: " + (", ".join(f"{k}={v}" for k, v in limits.items()) or "no limits")[:200])
            messages.success(request, f"Access for {u.username} saved.")
        elif action == "reset_2fa":
            u = get_object_or_404(User, pk=safe_int(request.POST.get("user_id"), 0))
            TwoFactor.objects.filter(user=u).delete()
            log("twofactor_reset_by_owner", actor=request.user, request=request, detail=u.username)
            messages.success(request, f"2FA reset for {u.username}; they will set it up again at next login.")
        return redirect("staff_users")
    users = User.objects.filter(is_staff=True).prefetch_related("groups").order_by("username")
    rows = []
    for u in users:
        roles, have = user_roles(u), levels(u)
        owner = ROLE_OWNER in roles
        areas = [] if owner else [{"key": key, "name": name, "level": have[key]} for key, name, may, _ in AREAS if roles & set(may)]
        rows.append({"user": u, "roles": roles, "tf": getattr(u, "twofactor", None), "owner": owner, "areas": areas,
                     "limited": sum(1 for a in areas if a["level"] != "full")})
    return render(request, "core/users.html", {"rows": rows, "all_roles": ROLES, "levels": LEVELS, "new_pw": request.session.pop("new_staff_password", None)})


@role_required(ROLE_OWNER, ROLE_COMPLIANCE)
def login_history(request):
    """Every login and failed login: when, who, from which address and device."""
    from django.db.models import Q
    from clients.models import AuditLog
    kinds = {"all": ("client_login", "staff_login", "login_failed", "twofactor_failed"), "failed": ("login_failed", "twofactor_failed"),
             "staff": ("staff_login",), "clients": ("client_login",)}
    show = request.GET.get("show") if request.GET.get("show") in kinds else "all"
    q = request.GET.get("q", "").strip()
    rows = AuditLog.objects.filter(action__in=kinds[show]).select_related("actor", "client__user")
    if q:
        rows = rows.filter(Q(ip__icontains=q) | Q(detail__icontains=q) | Q(actor__username__icontains=q) | Q(client__user__email__icontains=q))
    return render(request, "core/logins.html", {"rows": rows[:500], "show": show, "q": q, "total": rows.count()})


@role_required(ROLE_OWNER, ROLE_COMPLIANCE)
def country_access(request):
    """Countries whose residents may not register, open accounts or deposit."""
    from .access import blocked_countries, set_blocked_countries
    from .countries import COUNTRY_CHOICES
    names = [name for name, _ in COUNTRY_CHOICES]
    if request.method == "POST":
        chosen = [c for c in request.POST.getlist("country") if c in names]
        set_blocked_countries(chosen)
        log("country_access_changed", actor=request.user, request=request, detail=f"{len(chosen)} blocked: {', '.join(chosen)}"[:250])
        messages.success(request, f"Saved: {len(chosen)} countries blocked.")
        return redirect("country_access")
    blocked = blocked_countries()
    return render(request, "core/countries.html", {"countries": [(n, n in blocked) for n in names], "count": len(blocked)})


@role_required(ROLE_OWNER)
def email_templates(request):
    """The emails the Owner can edit, and a place to add the old CRM's JSON files. Nothing is sent from here."""
    from . import email_templates as et
    from .models import EmailTemplate
    if request.method == "POST":
        texts, big = [], False
        for f in request.FILES.getlist("files")[:20]:
            if f.size > 2_000_000:
                big = True
                continue
            texts.append((f.name, f.read().decode("utf-8-sig", errors="replace")))
        if not texts:
            messages.error(request, "Choose one or more .json files (each up to 2 MB)." if not big else "Those files are too big (2 MB at most).")
            return redirect("email_templates")
        r = et.import_templates(texts=texts)
        log("email_templates_imported", actor=request.user, request=request, detail=f"{len(r['added'])} added, {len(r['updated'])} updated")
        messages.success(request, f"{len(r['added'])} template(s) added, {len(r['updated'])} updated.")
        for line in r["problems"][:15]:
            messages.warning(request, "Could not map: " + line)
        return redirect("email_templates")
    return render(request, "core/email_templates.html", {"templates": EmailTemplate.objects.all()})


@role_required(ROLE_OWNER)
def email_template_edit(request, pk):
    from . import email_templates as et
    from .models import EmailTemplate
    t = get_object_or_404(EmailTemplate, pk=pk)
    if request.method == "POST":
        t.name = request.POST.get("name", t.name).strip()[:160] or t.name
        t.subject = request.POST.get("subject", t.subject).strip()[:255] or t.subject
        t.body = request.POST.get("body", t.body)
        t.is_active = request.POST.get("is_active") == "on"
        t.save()
        log("email_template_changed", actor=request.user, request=request, detail=t.type)
        messages.success(request, "Saved.")
        return redirect("email_template_edit", pk=t.pk)
    names = et.variables_in(t)
    subject, preview = et.render_template(t, {n: f"[{n}]" for n in names})
    return render(request, "core/email_template_edit.html", {"t": t, "variables": names, "preview_subject": subject, "preview": preview})


@role_required(ROLE_OWNER)
def usd_inr_rate_page(request):
    """The fixed dollar to rupee rate for RameePay deposits. Only the Owner can change it, and every change is written down."""
    from . import rates
    from .models import SettingChange
    current = rates.usd_inr_rate()
    if request.method == "POST":
        try:
            new = rates.parse_rate(request.POST.get("rate", ""))
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("usd_inr_rate")
        if new == current:
            messages.info(request, "That is the rate already in use. Nothing changed.")
            return redirect("usd_inr_rate")
        note = request.POST.get("note", "").strip()[:255]
        Setting.set(rates.KEY, str(new))
        SettingChange.objects.create(key=rates.KEY, old_value=str(current), new_value=str(new), note=note, changed_by=request.user)
        log("settings_changed", actor=request.user, request=request, detail=f"USD to INR rate {current} -> {new}")
        messages.success(request, f"Saved. New RameePay deposits use {new} rupees for 1 dollar. Orders already made keep the rate they were made with.")
        return redirect("usd_inr_rate")
    return render(request, "core/usd_inr_rate.html", {"rate": current, "example": rates.inr_for(50, current), "changes": SettingChange.objects.filter(key=rates.KEY).select_related("changed_by")[:50]})
