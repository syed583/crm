"""Who in the team may do what (least privilege), and which countries are not served."""

from __future__ import annotations

import json

from .models import ROLE_COMPLIANCE, ROLE_FINANCE, ROLE_OWNER, ROLE_SUPPORT, Setting, has_role

# action -> the roles allowed. The Owner is always allowed.
PERMISSIONS = {
    "kyc": (ROLE_OWNER, ROLE_COMPLIANCE),                          # approve identity, judge and scan documents
    "documents": (ROLE_OWNER, ROLE_COMPLIANCE, ROLE_FINANCE),      # open identity documents
    "open_account": (ROLE_OWNER, ROLE_COMPLIANCE, ROLE_FINANCE),   # create MT5 accounts for clients
    "password": (ROLE_OWNER, ROLE_COMPLIANCE, ROLE_SUPPORT),       # reset MT5 passwords
}


def allowed(user, what: str) -> bool:
    return bool(user.is_authenticated and user.is_staff and has_role(user, *PERMISSIONS[what]))


def permissions_of(user) -> dict[str, bool]:
    return {what: allowed(user, what) for what in PERMISSIONS}


def refusal(what: str) -> str:
    return f"Your role cannot do this. It needs: {', '.join(PERMISSIONS[what])}."


def blocked_countries() -> set[str]:
    try:
        return set(json.loads(Setting.get("blocked_countries") or "[]"))
    except ValueError:
        return set()


def set_blocked_countries(names) -> None:
    Setting.set("blocked_countries", json.dumps(sorted(set(names))))


def is_blocked(country: str) -> bool:
    return bool(country) and country.strip().lower() in {c.lower() for c in blocked_countries()}
