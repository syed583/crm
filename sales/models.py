"""Leads, pipeline stages, tasks, activities, message templates and lead scoring (PRD 6.1 to 6.4)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone as dj_tz

from clients.models import Client


class Stage(models.Model):
    """Pipeline stage. Seeded with the PRD pipeline; editable in settings."""

    name = models.CharField(max_length=40, unique=True)
    sort_order = models.PositiveIntegerField(default=0)
    is_won = models.BooleanField(default=False, help_text="Counts as converted (Funded / Active)")
    is_lost = models.BooleanField(default=False, help_text="Churned")
    requires_deposit = models.BooleanField(default=False, help_text="Only reachable once the client has a completed deposit")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order"]

    def __str__(self) -> str:
        return self.name

    DEFAULTS = [
        ("New", False, False, False), ("Contacted", False, False, False), ("Qualified", False, False, False),
        ("KYC pending", False, False, False), ("Verified", False, False, False), ("Funded", True, False, True), ("Active", True, False, True),
        ("Dormant", False, False, False), ("Churned", False, True, False),
    ]

    @classmethod
    def seed(cls):
        for i, (name, won, lost, dep) in enumerate(cls.DEFAULTS):
            cls.objects.get_or_create(name=name, defaults={"sort_order": i, "is_won": won, "is_lost": lost, "requires_deposit": dep})
        cls.ensure_verified()

    @classmethod
    def ensure_verified(cls):
        """The 'Verified' stage sits right after 'KYC pending': identity approved, no deposit yet. Added once to older pipelines,
        where the clients already approved and still shown as 'KYC pending' move into it."""
        if cls.objects.filter(name="Verified").exists():
            return
        kyc = cls.objects.filter(name="KYC pending").first()
        if kyc is None:
            return
        from django.db.models import F
        cls.objects.filter(sort_order__gt=kyc.sort_order).update(sort_order=F("sort_order") + 1)
        verified = cls.objects.create(name="Verified", sort_order=kyc.sort_order + 1)
        from django.utils import timezone
        Lead.objects.filter(stage=kyc, client__kyc_status="approved").update(stage=verified, stage_changed_at=timezone.now())


class Lead(models.Model):
    """A prospect. Converting creates (or links) a Client; the lead keeps the history."""

    first_name = models.CharField(max_length=60)
    last_name = models.CharField(max_length=60, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    country = models.CharField(max_length=80, blank=True)
    language = models.CharField(max_length=40, blank=True)
    timezone = models.CharField(max_length=40, blank=True)
    preferred_channel = models.CharField(max_length=12, blank=True, choices=[("call", "Call"), ("email", "Email"), ("whatsapp", "WhatsApp")])
    source = models.CharField(max_length=60, blank=True, help_text="web form, csv import, api, referral, walk-in ...")
    utm_source = models.CharField(max_length=80, blank=True)
    utm_medium = models.CharField(max_length=80, blank=True)
    utm_campaign = models.CharField(max_length=120, blank=True)
    landing_page = models.CharField(max_length=255, blank=True)
    tags = models.CharField(max_length=200, blank=True, help_text="comma separated")
    stage = models.ForeignKey(Stage, on_delete=models.PROTECT, related_name="leads")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads")
    score = models.IntegerField(default=0)
    consent_call = models.BooleanField(default=False)
    consent_email = models.BooleanField(default=False)
    consent_whatsapp = models.BooleanField(default=False)
    client = models.OneToOneField(Client, null=True, blank=True, on_delete=models.SET_NULL, related_name="lead")
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    stage_changed_at = models.DateTimeField(default=dj_tz.now)
    last_contact_at = models.DateTimeField(null=True, blank=True)
    duplicate_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="duplicates")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.first_name} {self.last_name}".strip() or self.email or self.phone

    @property
    def full_name(self) -> str:
        return str(self)

    @property
    def tag_list(self) -> list[str]:
        return [t.strip() for t in self.tags.split(",") if t.strip()]

    @staticmethod
    def normalise_phone(phone: str) -> str:
        return "".join(ch for ch in (phone or "") if ch.isdigit())

    def find_duplicate(self):
        qs = Lead.objects.exclude(pk=self.pk) if self.pk else Lead.objects.all()
        if self.email:
            dup = qs.filter(email__iexact=self.email).first()
            if dup:
                return dup
        digits = self.normalise_phone(self.phone)
        if len(digits) >= 7:
            for cand in qs.exclude(phone="").only("id", "phone")[:5000]:
                if self.normalise_phone(cand.phone)[-9:] == digits[-9:]:
                    return cand
        return None


class AssignmentRule(models.Model):
    """Auto-assign new leads: by country (or any) to a staff user, round-robin among matches."""

    country = models.CharField(max_length=80, blank=True, help_text="Empty = any country")
    language = models.CharField(max_length=40, blank=True, help_text="Empty = any language")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="assignment_rules")
    active = models.BooleanField(default=True)
    last_assigned_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.country or 'any'} / {self.language or 'any'} -> {self.user}"

    @classmethod
    def pick(cls, lead: "Lead"):
        rules = cls.objects.filter(active=True).select_related("user")
        exact = [r for r in rules if (not r.country or r.country.lower() == (lead.country or "").lower())
                 and (not r.language or r.language.lower() == (lead.language or "").lower())]
        specific = [r for r in exact if r.country or r.language] or exact
        if not specific:
            return None
        rule = sorted(specific, key=lambda r: r.last_assigned_at or dj_tz.make_aware(dj_tz.datetime(2000, 1, 1)))[0]
        rule.last_assigned_at = dj_tz.now()
        rule.save(update_fields=["last_assigned_at"])
        return rule.user


class ScoringRule(models.Model):
    """Configurable lead scoring: field OP value => points."""

    FIELDS = [("country", "Country"), ("source", "Source"), ("utm_campaign", "UTM campaign"), ("language", "Language"),
              ("preferred_channel", "Preferred channel"), ("tags", "Tags"), ("has_phone", "Has phone"), ("has_email", "Has email")]
    OPS = [("eq", "equals"), ("contains", "contains"), ("ne", "not equals")]
    field = models.CharField(max_length=20, choices=FIELDS)
    op = models.CharField(max_length=10, choices=OPS, default="eq")
    value = models.CharField(max_length=120, blank=True)
    points = models.IntegerField(default=10)
    active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return f"{self.field} {self.op} {self.value!r}: {self.points:+d}"

    def matches(self, lead: Lead) -> bool:
        if self.field == "has_phone":
            return bool(lead.phone)
        if self.field == "has_email":
            return bool(lead.email)
        actual = (getattr(lead, self.field, "") or "").lower()
        want = (self.value or "").lower()
        return {"eq": actual == want, "ne": actual != want, "contains": want in actual}[self.op]

    @classmethod
    def score(cls, lead: Lead) -> int:
        return sum(r.points for r in cls.objects.filter(active=True) if r.matches(lead))


class Task(models.Model):
    """Follow-up with a due date. Shows as overdue / due today on the dashboard."""

    title = models.CharField(max_length=160)
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.CASCADE, related_name="tasks")
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.CASCADE, related_name="tasks")
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks")
    due_at = models.DateTimeField()
    done = models.BooleanField(default=False)
    done_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["done", "due_at"]

    def __str__(self) -> str:
        return self.title

    @property
    def overdue(self) -> bool:
        return not self.done and self.due_at < dj_tz.now()

    @property
    def subject(self):
        return self.client or self.lead


class Activity(models.Model):
    """One logged touch: note, call, email, WhatsApp, meeting, or a system event."""

    class Type(models.TextChoices):
        NOTE = "note", "Note"
        CALL = "call", "Call"
        EMAIL = "email", "Email"
        WHATSAPP = "whatsapp", "WhatsApp"
        MEETING = "meeting", "Meeting"
        SYSTEM = "system", "System"

    class Direction(models.TextChoices):
        OUT = "out", "Outbound"
        IN = "in", "Inbound"
        NONE = "", "-"

    type = models.CharField(max_length=10, choices=Type.choices)
    direction = models.CharField(max_length=4, choices=Direction.choices, blank=True, default="")
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.CASCADE, related_name="activities")
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.CASCADE, related_name="activities")
    subject = models.CharField(max_length=160, blank=True)
    body = models.TextField(blank=True)
    outcome = models.CharField(max_length=40, blank=True, help_text="e.g. answered, no answer, callback, interested, not interested")
    duration_sec = models.PositiveIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=dj_tz.now)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "activities"

    def __str__(self) -> str:
        return f"{self.get_type_display()} {self.subject}".strip()


class MessageTemplate(models.Model):
    """Email / WhatsApp templates. Placeholders: {first_name} {last_name} {company} {agent}."""

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        WHATSAPP = "whatsapp", "WhatsApp"

    channel = models.CharField(max_length=10, choices=Channel.choices)
    name = models.CharField(max_length=80)
    subject = models.CharField(max_length=160, blank=True)
    body = models.TextField()
    approved = models.BooleanField(default=False, help_text="WhatsApp Business templates must be approved by Meta before use")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["channel", "name"]
        unique_together = [("channel", "name")]

    def __str__(self) -> str:
        return f"{self.get_channel_display()}: {self.name}"

    def render(self, person, agent=None, company: str = "") -> tuple[str, str]:
        ctx = {"first_name": getattr(person, "first_name", "") or getattr(getattr(person, "user", None), "first_name", ""),
               "last_name": getattr(person, "last_name", "") or getattr(getattr(person, "user", None), "last_name", ""),
               "company": company, "agent": (agent.get_full_name() or agent.username) if agent else ""}
        fmt = lambda s: s.format_map(_Safe(ctx))
        return fmt(self.subject), fmt(self.body)


class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"
