"""Limiting wrong passwords, wrong two-factor codes and password-reset requests.

Counting is kept in the database so it survives a restart. The check sits in an authentication backend that runs
first, so every way of logging in with a password is covered, including the database admin.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.dispatch import receiver
from django.utils import timezone

WINDOW = timedelta(minutes=15)
PER_ACCOUNT_AND_ADDRESS = 5
PER_ACCOUNT = 20
PER_ADDRESS = 30
OTP_TRIES = 5
LOCKED_MESSAGE = "Too many wrong tries. Please wait 15 minutes, or reset your password."


def address_of(request) -> str:
    return (request.META.get("REMOTE_ADDR") or "")[:45] if request is not None else ""


def identity(name: str) -> str:
    """The same counter whether the person types their email or their username."""
    name = (name or "").strip().lower()
    user = get_user_model().objects.filter(Q(username__iexact=name) | Q(email__iexact=name)).order_by("id").first() if name else None
    return f"u:{user.pk}" if user else name[:150]


def record(kind: str, who: str, address: str) -> None:
    from .models import LoginAttempt
    LoginAttempt.objects.create(kind=kind, who=who[:150], address=address)
    LoginAttempt.objects.filter(at__lt=timezone.now() - timedelta(days=2)).delete()


def count(kind: str, *, who: str | None = None, address: str | None = None, window: timedelta = WINDOW) -> int:
    from .models import LoginAttempt
    q = LoginAttempt.objects.filter(kind=kind, at__gte=timezone.now() - window)
    if who is not None:
        q = q.filter(who=who)
    if address is not None:
        q = q.filter(address=address)
    return q.count()


def clear(who: str, *, kinds=("login", "otp")) -> None:
    from .models import LoginAttempt
    LoginAttempt.objects.filter(who=who, kind__in=kinds).delete()


KNOWN_ADDRESS_DAYS = 60


def known_address(who: str, address: str) -> bool:
    """Has this person signed in to this account from this address in the last two months?"""
    if not (who.startswith("u:") and address):
        return False
    from clients.models import AuditLog
    since = timezone.now() - timedelta(days=KNOWN_ADDRESS_DAYS)
    pk = who[2:]
    return AuditLog.objects.filter(action__in=("client_login", "staff_login"), ip=address, at__gte=since).filter(
        Q(actor_id=pk) | Q(client__user_id=pk)).exists()


def login_locked(name: str, address: str) -> bool:
    """The account-wide limit is not held against the owner's own addresses, so a stranger who keeps typing wrong passwords
    for a known email cannot keep that person out; the limits per address and per account-and-address still apply to everyone."""
    who = identity(name)
    if count("login", who=who, address=address) >= PER_ACCOUNT_AND_ADDRESS:
        return True
    if address and count("login", address=address) >= PER_ADDRESS:
        return True
    return count("login", who=who) >= PER_ACCOUNT and not known_address(who, address)


class LockoutBackend:
    """Listed first: when locked it stops the other backends from even checking the password.

    It deliberately has no get_user, so Django never records it as the way a session was logged in.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is not None and login_locked(username, address_of(request)):
            raise PermissionDenied
        return None


@receiver(user_login_failed)
def _failed(sender, credentials, request=None, **kwargs):
    name = credentials.get("username") or ""
    address = address_of(request)
    if name and not login_locked(name, address):   # tries made while locked do not extend the wait
        record("login", identity(name), address)
        if count("login", who=identity(name), address=address) == PER_ACCOUNT_AND_ADDRESS:
            from clients.models import log
            who = identity(name)
            user = get_user_model().objects.filter(pk=who[2:]).first() if who.startswith("u:") else None
            log("login_locked", request=request, detail=user.username if user else "an unknown name")


@receiver(user_logged_in)
def _succeeded(sender, request, user, **kwargs):
    from .models import LoginAttempt
    LoginAttempt.objects.filter(kind="login", who=f"u:{user.pk}", address=address_of(request)).delete()


SIGNUPS_PER_ADDRESS = 10     # in 15 minutes: also slows anyone testing which emails have an account


def too_many_signups(request) -> bool:
    """Count this sign-up attempt against the caller's address."""
    address = address_of(request)
    record("signup", "", address)
    return count("signup", address=address) > SIGNUPS_PER_ADDRESS
