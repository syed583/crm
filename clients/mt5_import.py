"""Bring the people who already trade on the MT5 server into the CRM, matched by email.

It only READS the MT5 server. What it writes is the CRM's own database: a client for each new email, and a link from each
real MT5 login to its client. The invitation email (a link to choose a password) is a separate step, sent in small batches.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections import Counter

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import PasswordResetTokenGenerator, default_token_generator
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.encoding import force_bytes
from django.utils.http import base36_to_int, urlsafe_base64_encode

from core.models import Setting
from mt5.manager_service import AccountState, ManagerServiceError, UserInfo, get_manager_service
from mt5.models import GroupMapping

from .models import Client, TradingAccount, log
from .services import AccountRuleError, attach_existing_login

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
INVITE_BATCH = 50                       # emails per click, so a mailbox is never flooded
INVITE_DAYS = 14                        # how long the invitation link works
MAX_ERRORS_SHOWN = 20

User = get_user_model()

SKIP_REASONS = {
    "linked": "Already linked to a CRM client",
    "not_real": "Demo, internal or other non-client account",
    "unmapped": "Group is not set up in Group mapping",
    "no_email": "No email on the MT5 account",
    "bad_email": "The email is not a valid address",
    "staff": "The email belongs to a staff member",
    "other_user": "The email belongs to a login that is not a client",
    "excluded": "Left out on purpose (named in the exclude list)",
}


class InviteTokenGenerator(PasswordResetTokenGenerator):
    """Like the password-reset link, but it works for two weeks: people open invitations days later."""
    key_salt = "clients.mt5_invitation"

    def check_token(self, user, token):
        if not (user and token):
            return False
        try:
            ts = base36_to_int(token.split("-")[0])
        except ValueError:
            return False
        if not constant_time_compare(self._make_token_with_timestamp(user, ts, self.secret), token):
            return False
        return (self._num_seconds(self._now()) - ts) <= INVITE_DAYS * 86400


invite_token_generator = InviteTokenGenerator()


class AnyResetToken:
    """What the set-password page accepts: a normal reset link or an invitation link."""

    def make_token(self, user):
        return default_token_generator.make_token(user)

    def check_token(self, user, token):
        return default_token_generator.check_token(user, token) or invite_token_generator.check_token(user, token)


@dataclasses.dataclass
class ImportRow:
    """One email: the MT5 logins to bring in, and the client they go to (an existing one, or a new one)."""
    email: str
    name: str
    country: str
    phone: str
    logins: list = dataclasses.field(default_factory=list)       # UserInfo
    client: Client | None = None

    @property
    def action(self) -> str:
        return "attach" if self.client else "create"


@dataclasses.dataclass
class ImportPlan:
    total: int = 0
    rows: list = dataclasses.field(default_factory=list)
    skipped: Counter = dataclasses.field(default_factory=Counter)
    skipped_accounts: list = dataclasses.field(default_factory=list)      # (login, group, reason)

    @property
    def to_create(self) -> int:
        return sum(1 for r in self.rows if r.action == "create")

    @property
    def to_attach(self) -> int:
        return sum(1 for r in self.rows if r.action == "attach")

    @property
    def accounts(self) -> int:
        return sum(len(r.logins) for r in self.rows)

    @property
    def skipped_rows(self) -> list:
        return [(SKIP_REASONS[k], n) for k, n in self.skipped.most_common()]


@dataclasses.dataclass
class ServerRead:
    """What the MT5 server holds for every login, read once. It can be saved to a file and used later without a connection."""
    users: list
    states: dict
    backend: str = "live"


def read_server() -> ServerRead:
    """One read-only pass over the MT5 server."""
    with get_manager_service() as svc:
        users = svc.users_in_group("*")
        states = svc.account_states([u.login for u in users])
        return ServerRead(users=users, states=states, backend=svc.backend)


def save_read(read: ServerRead, path) -> None:
    data = {"backend": read.backend, "users": [dataclasses.asdict(u) for u in read.users],
            "states": {str(k): dataclasses.asdict(v) for k, v in read.states.items()}}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def load_read(path) -> ServerRead:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return ServerRead(users=[UserInfo(**u) for u in data["users"]], states={int(k): AccountState(**v) for k, v in data["states"].items()}, backend=data["backend"])


def build_plan(read: ServerRead | None = None, exclude=()) -> ImportPlan:
    """Decide, per email, what the import would do, from a read of the MT5 server (made now, or a saved one). Nothing is written anywhere."""
    users = (read or read_server()).users
    kinds = {m.group.name: m.kind for m in GroupMapping.objects.select_related("group")}
    linked = set(TradingAccount.objects.values_list("login", flat=True))
    plan = ImportPlan(total=len(users))
    by_email: dict[str, ImportRow] = {}
    def skip(u, why):
        plan.skipped[why] += 1
        plan.skipped_accounts.append((u.login, u.group, SKIP_REASONS[why]))

    for u in users:
        email = (u.email or "").strip().lower()
        kind = kinds.get(u.group)
        if u.login in exclude:
            skip(u, "excluded")
        elif u.login in linked:
            skip(u, "linked")
        elif kind is None or kind in ("", "unassigned"):
            skip(u, "unmapped")
        elif kind != "live":
            skip(u, "not_real")
        elif not email:
            skip(u, "no_email")
        elif not EMAIL_RE.match(email) or len(email) > 150:
            skip(u, "bad_email")
        else:
            row = by_email.get(email)
            if row is None:
                row = by_email[email] = ImportRow(email=email, name=(u.name or "").strip(), country=(u.country or "").strip(), phone=(u.phone or "").strip())
            row.logins.append(u)
    for email, row in sorted(by_email.items()):
        existing = User.objects.filter(email__iexact=email).first() or User.objects.filter(username__iexact=email).first()
        if existing is not None:
            client = getattr(existing, "client", None) if not existing.is_staff else None
            if client is None:
                for u in row.logins:
                    skip(u, "staff" if existing.is_staff else "other_user")
                continue
            row.client = client
        plan.rows.append(row)
    return plan


def _names(full: str) -> tuple[str, str]:
    parts = (full or "").split()
    return (parts[0][:150] if parts else ""), " ".join(parts[1:])[:150]


def apply_plan(actor, request=None, read: ServerRead | None = None, exclude=()) -> dict:
    """Create the clients and attach the logins. Without a saved read, the server is read again now, so the plan is never stale."""
    read = read or read_server()
    plan = build_plan(read, exclude=exclude)
    states = read.states
    done = {"created": 0, "matched": 0, "attached": 0, "errors": []}
    for row in plan.rows:
        try:
            with transaction.atomic():
                client = row.client
                if client is None:
                    first, last = _names(row.name)
                    user = User.objects.create_user(username=row.email, email=row.email, password=None, first_name=first, last_name=last)
                    client = Client.objects.create(user=user, country=row.country[:80], phone="".join(ch for ch in row.phone if ch.isdigit() or ch == "+")[:40],
                                                   imported_from_mt5=True)
                    log("client_imported", actor=actor, client=client, request=request, detail=f"from MT5 login {row.logins[0].login}")
                    done["created"] += 1
                else:
                    done["matched"] += 1
                for info in row.logins:
                    st = states.get(info.login)
                    if st is not None:
                        info = dataclasses.replace(info, balance=st.balance, equity=st.equity, credit=st.credit)
                    attach_existing_login(client, info, actor=actor, request=request, backend=read.backend)
                    done["attached"] += 1
        except (AccountRuleError, ManagerServiceError) as exc:
            if len(done["errors"]) < MAX_ERRORS_SHOWN:
                done["errors"].append(f"{row.email}: {exc}")
    return done


# ---- the invitation email ------------------------------------------------------------------------------------------

def email_ready() -> bool:
    """False while mails would only be written to the console: an invitation must never be marked as sent then."""
    backend = (settings.MAILERS.get("default", {}) or {}).get("BACKEND", "")
    return bool(backend) and not backend.endswith(("console.EmailBackend", "dummy.EmailBackend"))


def waiting_invitations():
    return [c for c in Client.objects.filter(imported_from_mt5=True, invited_at__isnull=True, user__is_active=True).select_related("user").order_by("pk")
            if not c.user.has_usable_password()]


def invitation_link(client: Client, base_url: str) -> str:
    uid = urlsafe_base64_encode(force_bytes(client.user.pk))
    return base_url.rstrip("/") + reverse("password_reset_confirm", args=[uid, invite_token_generator.make_token(client.user)])


def send_invitations(actor, base_url: str, limit: int = INVITE_BATCH, request=None) -> dict:
    """Send up to `limit` invitations. A client is marked as invited only after the mail was handed to the mail server."""
    if not email_ready():
        raise AccountRuleError("Email is not set up yet (CRM_SMTP_HOST), so nothing was sent.")
    limit = max(1, min(int(limit), INVITE_BATCH))
    company = Setting.get("company_name") or "our"
    sent, failed, errors, waiting = 0, 0, [], waiting_invitations()
    for client in waiting[:limit]:
        text = render_to_string("email/invitation.txt", {"company": company, "name": client.user.first_name, "link": invitation_link(client, base_url),
                                                           "days": INVITE_DAYS, "support_email": Setting.get("support_email")})
        try:
            EmailMultiAlternatives(f"Your {company} account is ready: choose your password", text, None, [client.user.email]).send()
        except Exception as exc:        # a bad address or a mail server problem must not stop the rest
            failed += 1
            if len(errors) < MAX_ERRORS_SHOWN:
                errors.append(f"{client.user.email}: {type(exc).__name__}")
            if failed >= 5 and sent == 0:
                break
            continue
        client.invited_at = timezone.now()
        client.save(update_fields=["invited_at"])
        log("client_invited", actor=actor, client=client, request=request, detail="invitation to choose a password sent")
        sent += 1
    return {"sent": sent, "failed": failed, "errors": errors, "left": len(waiting) - sent}
