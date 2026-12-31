"""Who in the team may do what (least privilege), and which countries are not served."""

from __future__ import annotations

import json

from .models import MONEY_ROLES, ROLE_COMPLIANCE, ROLE_FINANCE, ROLE_OWNER, ROLE_SUPPORT, ROLES, Setting, StaffAccess, has_role

# action -> the roles allowed. The Owner is always allowed.
PERMISSIONS = {
    "kyc": (ROLE_OWNER, ROLE_COMPLIANCE),                          # approve identity, judge and scan documents
    "documents": (ROLE_OWNER, ROLE_COMPLIANCE, ROLE_FINANCE),      # open identity documents
    "open_account": (ROLE_OWNER, ROLE_COMPLIANCE, ROLE_FINANCE),   # create MT5 accounts for clients
    "password": (ROLE_OWNER, ROLE_COMPLIANCE, ROLE_SUPPORT),       # reset MT5 passwords
}


# parts of the admin the Owner can limit per person: key, name, roles that use it at all, page names in it
AREAS = (
    ("clients", "Clients", ROLES, ("staff_clients", "staff_client_detail", "staff_new_client", "staff_client_application", "staff_client_files",
                                   "staff_account_detail", "staff_mt5_users", "staff_mt5_import", "staff_search", "client_activity",
                                   "call_panel", "call_start", "call_log", "call_notify")),
    ("kyc", "KYC and identity documents", ROLES, ("staff_kyc_queue", "staff_document")),
    ("money", "Deposits, withdrawals and wallets", ROLES, ("staff_transactions", "staff_transaction_review", "staff_post_transaction",
                                                           "staff_wallets", "account_desk", "money_csv")),
    ("support", "Support", ROLES, ("staff_tickets", "staff_ticket", "staff_ticket_messages", "complaint_register")),
    ("sales", "Leads and tasks", ROLES, ("leads", "kanban", "lead_new", "lead_import", "lead_detail", "lead_move", "tasks", "task_done")),
    ("reports", "Reports", ROLES, ("reports", "reports_sales", "reports_money", "client_accounts", "team_report", "reports_managers")),
    ("books", "Live P/L, summary and symbols", MONEY_ROLES, ("live_pnl", "live_pnl_json", "summary", "symbol_groups", "trade_costs", "bridge_status")),
    ("ib", "IB partners", MONEY_ROLES, ("staff_ibs", "staff_ib_detail", "staff_ib_assign", "staff_ib_proof", "staff_ib_tree", "staff_ib_payouts", "ib_guide")),
    ("trading", "Copy trading and PAMM", MONEY_ROLES, ("staff_strategies", "staff_pamm", "staff_pamm_fund")),
    ("offers", "Bonuses and competitions", ROLES, ("offer_awards", "staff_contests", "staff_leaderboard")),
    ("mt5", "MT5 check and group mapping", ROLES, ("staff_mt5_check", "staff_mt5_reconcile", "staff_mt5_attach", "group_mapping", "group_detail", "auto_accounts", "run_import")),
    ("security", "Login history and countries", (ROLE_OWNER, ROLE_COMPLIANCE), ("login_history", "country_access")),
)
AREA_OF_PAGE = {page: key for key, _, _, pages in AREAS for page in pages}
LEVELS = (("full", "Full"), ("view", "Look only"), ("none", "Hidden"))
# what each special permission needs from the person's limits: the area, and whether looking is enough
NEEDS = {"kyc": ("kyc", False), "documents": ("kyc", True), "open_account": ("clients", False), "password": ("clients", False)}


def level(user, area: str) -> str:
    """full, view or none. The Owner is never limited."""
    if has_role(user, ROLE_OWNER):
        return "full"
    row = StaffAccess.objects.filter(user=user).first()
    return (row.limits.get(area, "full") if row else "full")


def levels(user) -> dict[str, str]:
    row = None if has_role(user, ROLE_OWNER) else StaffAccess.objects.filter(user=user).first()
    return {key: (row.limits.get(key, "full") if row else "full") for key, *_ in AREAS}


def allowed(user, what: str) -> bool:
    if not (user.is_authenticated and user.is_staff and has_role(user, *PERMISSIONS[what])):
        return False
    area, looking_is_enough = NEEDS[what]
    have = level(user, area)
    return have == "full" or (looking_is_enough and have == "view")


def permissions_of(user) -> dict[str, bool]:
    return {what: allowed(user, what) for what in PERMISSIONS}


def refusal(what: str) -> str:
    return f"Your role cannot do this. It needs: {', '.join(PERMISSIONS[what])}, without an access limit."


def blocked_countries() -> set[str]:
    try:
        return set(json.loads(Setting.get("blocked_countries") or "[]"))
    except ValueError:
        return set()


def set_blocked_countries(names) -> None:
    Setting.set("blocked_countries", json.dumps(sorted(set(names))))


def is_blocked(country: str) -> bool:
    return bool(country) and country.strip().lower() in {c.lower() for c in blocked_countries()}
