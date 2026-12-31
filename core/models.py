"""Cross-cutting pieces: roles, two-factor secrets, tenant settings and branding."""

from __future__ import annotations

import threading

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.signals import request_finished, request_started
from django.db import models
from django.db.models.signals import post_delete, post_save

# Staff roles (PRD 5C admin roles). Django auth Groups carry them.
ROLE_OWNER = "Owner"          # the super admin: everything, including the Owner-only settings and Team & access
ROLE_ADMIN = "Admin"          # every other role's work (Compliance, Finance, Sales, Support), but not the Owner-only settings
ROLE_FINANCE = "Finance"
ROLE_SALES = "Sales"
ROLE_SUPPORT = "Support"
ROLE_COMPLIANCE = "Compliance"
ROLES = (ROLE_OWNER, ROLE_ADMIN, ROLE_COMPLIANCE, ROLE_FINANCE, ROLE_SALES, ROLE_SUPPORT)
ADMIN_INCLUDES = (ROLE_COMPLIANCE, ROLE_FINANCE, ROLE_SALES, ROLE_SUPPORT)
ROLE_LABELS = {ROLE_OWNER: "Super admin (Owner)", ROLE_ADMIN: "Admin (all work, no owner settings)"}
# roles that may see coverage / LP / A-book-B-book views and approve money
MONEY_ROLES = (ROLE_OWNER, ROLE_FINANCE)
# The settlement desk is outside the CRM: its own page, and its own login made on the server (create_settlement_login). This group marks that
# login. No CRM role opens the desk, not even Owner, and the desk login gets no CRM page: it is not in ROLES.
ROLE_SETTLEMENT = "Settlement desk"


def user_roles(user) -> set[str]:
    if not user.is_authenticated:
        return set()
    if user.is_superuser:
        return set(ROLES)
    names = set(user.groups.filter(name__in=ROLES).values_list("name", flat=True))
    if ROLE_ADMIN in names:                  # an Admin does the work of every role below the Owner
        names |= set(ADMIN_INCLUDES)
    return names


def has_role(user, *roles) -> bool:
    return bool(user_roles(user) & set(roles))


def can_settle(user) -> bool:
    """Is this the settlement desk's own login? Only it adds or withdraws funds there."""
    if not (user.is_authenticated and user.is_staff and user.is_active):
        return False
    return user.groups.filter(name=ROLE_SETTLEMENT).exists()


def ensure_roles() -> None:
    for name in ROLES + (ROLE_SETTLEMENT,):
        Group.objects.get_or_create(name=name)


class TwoFactor(models.Model):
    """TOTP (authenticator app) secret per user. Staff must have one; clients need one to reveal MT5 passwords."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="twofactor")
    secret = models.CharField(max_length=64)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_used_counter = models.BigIntegerField(default=0, help_text="Prevents a code being replayed")
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def enabled(self) -> bool:
        return self.confirmed_at is not None

    def __str__(self) -> str:
        return f"2FA for {self.user} ({'on' if self.enabled else 'pending'})"


class Setting(models.Model):
    """Tenant-level settings editable by the owner: branding, lead API key, retention, SMTP sender."""

    key = models.CharField(max_length=60, unique=True)
    value = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.key

    DEFAULTS = {
        "company_name": "Forex CRM",
        "brand_colour": "#0f5fd6",
        "logo_url": "",
        "support_email": "",
        "support_phone": "",
        "lead_api_key": "",
        "kyc_retention_years": "7",
        "kyc_expiry_alert_days": "30",
        "session_hours": "8",
        "webterminal_url": "",
        "copy_settle_days": "7",
        "auto_jobs_minutes": "5",
        "ib_max_depth": "5",
        "ib_hold_days": "0",
        "usd_inr_rate": "100",
        "demo_start_balance": "10000",  # practice money every new demo account starts with, USD (0 = none)
        "call_caller_name": "STG Markets",     # the broker name a client sees on an incoming call
        "calls_enabled": "1",                  # voice calls inside the CRM (0 = off)
        "demo_cleanup": "live_opened",  # the demo account is removed when the client opens a live account (Settings > General can change it)
    }

    @classmethod
    def get(cls, key: str) -> str:
        seen = getattr(_request_scope, "values", None)     # a dict only while a web request is running
        if seen is not None and key in seen:
            value = seen[key]
        else:
            row = cls.objects.filter(key=key).first()
            value = row.value if row else None
            if seen is not None:
                seen[key] = value
        return value if value not in (None, "") else cls.DEFAULTS.get(key, "")

    @classmethod
    def set(cls, key: str, value: str) -> None:
        cls.objects.update_or_create(key=key, defaults={"value": value})
        _forget_settings()

    @classmethod
    def all_values(cls) -> dict:
        out = dict(cls.DEFAULTS)
        out.update({r.key: r.value for r in cls.objects.all() if r.value != ""})
        return out


# One page asks for the same setting many times (the logo, the company name, a switch on every tile). While a web request is
# running each setting is read from the database once. The memory is dropped when the request ends, and whenever a setting
# is saved or deleted, so nothing is ever kept between two requests and a change is seen at once.
_request_scope = threading.local()


def _begin_request(**kwargs) -> None:
    _request_scope.values = {}


def _end_request(**kwargs) -> None:
    _request_scope.values = None


def _forget_settings(**kwargs) -> None:
    seen = getattr(_request_scope, "values", None)
    if seen is not None:
        seen.clear()


request_started.connect(_begin_request, dispatch_uid="setting_reads_begin")
request_finished.connect(_end_request, dispatch_uid="setting_reads_end")
post_save.connect(_forget_settings, sender=Setting, dispatch_uid="setting_reads_saved")
post_delete.connect(_forget_settings, sender=Setting, dispatch_uid="setting_reads_deleted")


class LoginAttempt(models.Model):
    """A wrong password, wrong two-factor code or password-reset request, counted for a short time."""
    kind = models.CharField(max_length=6)
    who = models.CharField(max_length=150)
    address = models.CharField(max_length=45, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["kind", "who", "at"])]

    def __str__(self) -> str:
        return f"{self.kind} {self.who} {self.at:%Y-%m-%d %H:%M}"


class TelegramLink(models.Model):
    """A person's Telegram chat. Clients get alerts about their own trades; Owner and Finance staff get credit alerts."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="telegram")
    chat_id = models.CharField(max_length=32, blank=True)
    code = models.CharField(max_length=40, blank=True)       # one-time code in the Connect link
    code_at = models.DateTimeField(null=True, blank=True)
    linked_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"Telegram of {self.user}"


class TelegramMessage(models.Model):
    """One alert that was sent, so the same trade is never announced twice."""

    key = models.CharField(max_length=80, unique=True)
    sent_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.key


class StaffAccess(models.Model):
    """Limits the Owner puts on one team member, on top of their role. Only ever takes access away."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="access_limits")
    limits = models.JSONField(default=dict, help_text='{area: "view" or "none"}; an area not listed is full')

    def __str__(self) -> str:
        return f"Limits for {self.user}"


class EmailTemplate(models.Model):
    """An email the Owner can edit in the admin panel: its subject and body use {{name}} places that are filled in when it is sent."""

    type = models.CharField(max_length=80, unique=True, help_text="The short name the CRM uses to find it, for example welcome")
    name = models.CharField(max_length=160, help_text="The name shown to staff")
    subject = models.CharField(max_length=255)
    body = models.TextField(help_text="HTML. Use {{name}} where a value goes")
    is_active = models.BooleanField(default=True)
    source = models.CharField(max_length=40, blank=True, help_text="Where it came from, for example the old CRM")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class SettingChange(models.Model):
    """Who changed a setting that matters for money, from what, to what, and when."""

    key = models.CharField(max_length=60, db_index=True)
    old_value = models.CharField(max_length=255, blank=True)
    new_value = models.CharField(max_length=255)
    note = models.CharField(max_length=255, blank=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-changed_at", "-pk"]

    def __str__(self) -> str:
        return f"{self.key}: {self.old_value} -> {self.new_value}"


class PushSubscription(models.Model):
    """A browser or phone that agreed to get a "<broker> is calling" notification while the CRM is closed (Web Push)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint = models.CharField(max_length=700, unique=True)        # the browser's own push address
    p256dh = models.CharField(max_length=200)                       # public key and secret the message is locked with
    auth = models.CharField(max_length=100)
    user_agent = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_sent = models.DateTimeField(null=True, blank=True)         # keeps an agent from flooding one person with calls

    def __str__(self) -> str:
        return f"push for {self.user_id}"
