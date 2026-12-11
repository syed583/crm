"""Support tickets with a chat-style thread (PRD 5C: live chat, ticket system and email in the CRM)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from clients.models import Client


class Ticket(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PENDING = "pending", "Waiting for client"
        CLOSED = "closed", "Closed"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Medium"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class Category(models.TextChoices):
        QUESTION = "question", "Question"
        COMPLAINT = "complaint", "Complaint"
        PAYMENT = "payment", "Deposit or withdrawal"
        ACCOUNT = "account", "My account"
        KYC = "kyc", "Identity check (KYC)"
        TECHNICAL = "technical", "Technical problem"

    class Channel(models.TextChoices):
        CHAT = "chat", "Live chat"
        TICKET = "ticket", "Ticket"
        EMAIL = "email", "Email"

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="tickets")
    subject = models.CharField(max_length=160)
    category = models.CharField(max_length=10, choices=Category.choices, default=Category.QUESTION)
    escalated_at = models.DateTimeField(null=True, blank=True)
    escalated_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    escalation_reason = models.CharField(max_length=255, blank=True)
    resolution = models.TextField(blank=True, help_text="How a complaint was settled")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    channel = models.CharField(max_length=10, choices=Channel.choices, default=Channel.TICKET)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    last_client_message_at = models.DateTimeField(null=True, blank=True)
    last_staff_message_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        return f"{self.ref} {self.subject}"

    @property
    def ref(self) -> str:
        """The ticket ID the client and the team quote, for example TKT-000001."""
        return f"TKT-{self.pk:06d}" if self.pk else "TKT-new"

    # payment is the most urgent for a client, then their account; KYC and everything else after. Complaints stay high.
    PRIORITY_OF_CATEGORY = {"payment": "high", "complaint": "high", "account": "normal", "kyc": "low", "question": "low", "technical": "low"}

    @classmethod
    def priority_for(cls, category: str) -> str:
        return cls.PRIORITY_OF_CATEGORY.get(category, cls.Priority.LOW)

    REPLY_HOURS = {"urgent": 2, "high": 8, "normal": 24, "low": 72}

    @property
    def reply_due(self):
        """When a waiting client should have had an answer."""
        if not self.needs_reply:
            return None
        since = self.last_client_message_at or self.created_at
        return since + timezone.timedelta(hours=self.REPLY_HOURS.get(self.priority, 24))

    @property
    def overdue(self) -> bool:
        due = self.reply_due
        return bool(due and due < timezone.now())

    @property
    def needs_reply(self) -> bool:
        return self.status != self.Status.CLOSED and (
            self.last_staff_message_at is None or (self.last_client_message_at and self.last_client_message_at > self.last_staff_message_at))


class TicketMessage(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    body = models.TextField()
    internal = models.BooleanField(default=False, help_text="Staff-only note, hidden from the client")
    created_at = models.DateTimeField(default=timezone.now)
    emailed = models.BooleanField(default=False)

    class Meta:
        ordering = ["created_at"]

    @property
    def from_staff(self) -> bool:
        return bool(self.author and self.author.is_staff)
