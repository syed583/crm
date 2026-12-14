"""Staff notifications: the bell in the top bar and the Notifications page.

They are read from the audit log the CRM already keeps, so nothing new is stored per event. Each staff member sees only
the events of their roles and of the parts of the admin they may open (the same rule as the Telegram admin alerts), and
never bank details or payment references. What a person has already seen is one number per person (the newest event
id they looked at), kept in Setting under "notif_seen:<user id>".
"""

from __future__ import annotations

from django.db.models import Max
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from .access import levels
from .models import ROLE_COMPLIANCE, ROLE_FINANCE, ROLE_OWNER, ROLE_SALES, ROLE_SUPPORT, ROLES, Setting, user_roles
from .telegram import CLIENT_EVENTS, EVENT_AREAS, STAFF_EVENTS, _event_text, _staff_event_text

FIRST_LOOK_DAYS = 7          # someone who never opened the page: events of the last week count as new
PAGE_SIZE = 50

# events shown in the bell on top of the Telegram admin alerts: (title, roles, area, show the detail text)
EXTRA_EVENTS = {
    "account_created": ("New trading account opened", ROLES, "clients", True),
    "live_login_not_in_series": ("A live account got a number outside the live series", (ROLE_OWNER,), "clients", True),
    "demo_funding_failed": ("A new demo account could not get its starting balance", (ROLE_OWNER,), "clients", True),
    "demo_not_available": ("A new client could not get a demo account", (ROLE_OWNER,), "clients", True),
    "demo_login_in_live_series": ("A demo account got a number inside the live series", (ROLE_OWNER,), "clients", True),
    "kyc_approved": ("Identity approved", (ROLE_OWNER, ROLE_COMPLIANCE), "kyc", False),
    "kyc_rejected": ("Identity rejected", (ROLE_OWNER, ROLE_COMPLIANCE), "kyc", False),
    "sumsub_red": ("Sumsub refused an identity check", (ROLE_OWNER, ROLE_COMPLIANCE), "kyc", True),
    "transaction_completed": ("Money movement done on MT5", (ROLE_OWNER, ROLE_FINANCE), "money", True),
    "transaction_rejected": ("Money request rejected", (ROLE_OWNER, ROLE_FINANCE), "money", False),
    "deposit_posted": ("Deposit posted by staff", (ROLE_OWNER, ROLE_FINANCE), "money", False),
    "withdrawal_posted": ("Withdrawal posted by staff", (ROLE_OWNER, ROLE_FINANCE), "money", False),
    "lead_created": ("New lead", (ROLE_OWNER, ROLE_SALES), "sales", True),
    "strategy_followed": ("A client started copying a trader", (ROLE_OWNER, ROLE_FINANCE), "trading", True),
    "strategy_unfollowed": ("A client stopped copying a trader", (ROLE_OWNER, ROLE_FINANCE), "trading", True),
    "ib_approved": ("Partner approved", (ROLE_OWNER, ROLE_SALES), "ib", False),
    "ticket_closed": ("Support ticket closed", (ROLE_OWNER, ROLE_SUPPORT), "support", False),
    "staff_created": ("New staff login", (ROLE_OWNER,), "security", True),
    "staff_roles_changed": ("Staff roles changed", (ROLE_OWNER,), "security", False),
    "staff_limits_changed": ("Staff access limits changed", (ROLE_OWNER,), "security", False),
    "settings_changed": ("Settings changed", (ROLE_OWNER,), "security", True),
}

# the groups on the Notifications page, by area
CATEGORIES = (("clients", "Clients and accounts"), ("kyc", "Identity (KYC)"), ("money", "Money"), ("support", "Support"),
              ("sales", "Leads"), ("ib", "Partners"), ("trading", "Copy trading and PAMM"), ("security", "Security and settings"))

# where each event is handled; otherwise the client's page
_LINKS = {"kyc_submitted": "staff_kyc_queue", "deposit_requested": "staff_transactions", "withdrawal_requested": "staff_transactions",
          "transaction_failed": "staff_transactions", "transfer_stuck": "staff_transactions", "gateway_payment_held": "staff_transactions",
          "wallet_transfer_failed": "staff_wallets", "ticket_opened": "staff_tickets", "complaint_opened": "staff_tickets",
          "ticket_escalated": "staff_tickets", "ticket_closed": "staff_tickets", "ib_applied": "staff_ibs", "ib_payout_requested": "staff_ib_payouts",
          "ib_payout_failed": "staff_ib_payouts", "ib_approved": "staff_ibs", "strategy_created": "staff_strategies",
          "strategy_followed": "staff_strategies", "strategy_unfollowed": "staff_strategies", "copy_trade_failed": "staff_strategies", "pamm_applied": "staff_pamm",
          "lead_created": "leads", "login_locked": "login_history", "staff_created": "staff_users", "staff_roles_changed": "staff_users",
          "staff_limits_changed": "staff_users", "settings_changed": "settings_general"}


def _area(action: str) -> str:
    if action in EXTRA_EVENTS:
        return EXTRA_EVENTS[action][2]
    return EVENT_AREAS.get(action, "money")


def _roles(action: str) -> tuple:
    return EXTRA_EVENTS[action][1] if action in EXTRA_EVENTS else STAFF_EVENTS[action][1]


def actions_for(user, category: str = "") -> list[str]:
    """The events this staff member may see (optionally of one category)."""
    if not (user.is_authenticated and user.is_staff):
        return []
    roles, have = user_roles(user), levels(user)          # read once: this runs on every staff page for the bell
    out = []
    for action in list(STAFF_EVENTS) + list(EXTRA_EVENTS):
        area = _area(action)
        if category and area != category:
            continue
        if roles & set(_roles(action)) and have.get(area, "full") != "none":
            out.append(action)
    return out


def _events(user, category: str = ""):
    from clients.models import AuditLog
    return AuditLog.objects.filter(action__in=actions_for(user, category))


def _seen_key(user) -> str:
    return f"notif_seen:{user.pk}"


def seen_mark(user) -> int | None:
    value = Setting.get(_seen_key(user))
    return int(value) if value.isdigit() else None


def unread_count(user) -> int:
    qs = _events(user)
    mark = seen_mark(user)
    if mark is None:
        qs = qs.filter(at__gte=timezone.now() - timezone.timedelta(days=FIRST_LOOK_DAYS))
    else:
        qs = qs.filter(id__gt=mark)
    return qs.count()


def mark_all_read(user) -> None:
    newest = _events(user).aggregate(m=Max("id"))["m"]
    if newest is not None:
        Setting.set(_seen_key(user), str(newest))


def _link(e) -> str:
    name = _LINKS.get(e.action)
    try:
        if name:
            return reverse(name)
        if e.client_id:
            return reverse("staff_client_detail", args=[e.client_id])
    except NoReverseMatch:
        pass
    return ""


def describe(e) -> dict:
    """What one row shows: title, the lines under it, its link and category. No bank details or payment references."""
    if e.action in STAFF_EVENTS:
        lines = _staff_event_text(e).split("\n")
        title, lines = lines[0], lines[1:]
    else:
        title, _, _, show_detail = EXTRA_EVENTS[e.action]
        lines = []
        if e.client:
            lines.append(f"{e.client} ({e.client.country})")
        if e.account:
            lines.append(f"Account {e.account.login}")
        if show_detail and e.detail:
            lines.append(e.detail)
    return {"id": e.pk, "at": e.at, "title": title, "lines": [l for l in lines if l], "link": _link(e), "area": _area(e.action),
            "by": (e.actor.get_full_name() or e.actor.username) if e.actor_id and e.actor else ""}


def page(user, category: str = "", number: int = 1) -> dict:
    qs = _events(user, category).select_related("client__user", "account", "actor").order_by("-id")
    total = qs.count()
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    number = min(max(number, 1), pages)
    mark = seen_mark(user)
    since = timezone.now() - timezone.timedelta(days=FIRST_LOOK_DAYS)
    rows = []
    for e in qs[(number - 1) * PAGE_SIZE: number * PAGE_SIZE]:
        row = describe(e)
        row["new"] = (e.pk > mark) if mark is not None else (e.at >= since)
        rows.append(row)
    return {"rows": rows, "total": total, "page": number, "pages": pages}


# ------------------------------------------------------------------ the client's own bell

# what the client bot is told, plus the copied trades (the bot announces those from MT5 itself)
CLIENT_BELL = CLIENT_EVENTS + ("copy_trade",)


def _client_events(client):
    from clients.models import AuditLog
    return AuditLog.objects.filter(client=client, action__in=CLIENT_BELL)


def _client_new(client, user):
    qs = _client_events(client)
    mark = seen_mark(user)
    return qs.filter(at__gte=timezone.now() - timezone.timedelta(days=FIRST_LOOK_DAYS)) if mark is None else qs.filter(id__gt=mark)


def client_unread(client, user) -> int:
    return _client_new(client, user).count()


def client_page(client, user) -> list[dict]:
    """The newest alerts, marked new or not; opening the page marks them as read."""
    new = set(_client_new(client, user).values_list("id", flat=True))
    rows = []
    for e in _client_events(client).select_related("account").order_by("-id")[:PAGE_SIZE]:
        text = _event_text(e)
        if text:
            rows.append({"at": e.at, "text": text, "new": e.pk in new})
    newest = _client_events(client).aggregate(m=Max("id"))["m"]
    if newest is not None:
        Setting.set(_seen_key(user), str(newest))
    return rows
