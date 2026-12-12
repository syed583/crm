"""A client who has moved on to a real account no longer needs the practice (demo) account: remove it, if the Owner wants that.

Owner's setting "demo_cleanup" (Settings > General):
    off            never remove them (a client keeps practising on demo next to the real account)
    live_opened    remove the client's demo accounts when they get a live account (the default)
    first_deposit  remove them only after the client's first real deposit
Only the client's own demo accounts are ever touched, and only after four checks: it is a demo account on this server, MT5
still holds it in the demo group we recorded, it is not in a competition, and MT5 agrees to delete it. If anything is
unclear the account is kept. A removed account is marked disabled here (its history stays) and the login is deleted on MT5.
"""

from __future__ import annotations

from core.models import Setting
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping

from .models import Client, TradingAccount, log

LIVE_OPENED, FIRST_DEPOSIT, OFF = "live_opened", "first_deposit", "off"
MODES = ((OFF, "Keep demo accounts"), (LIVE_OPENED, "Delete the demo account when the client gets a live account"), (FIRST_DEPOSIT, "Delete it after the client's first deposit"))


def mode() -> str:
    value = Setting.get("demo_cleanup")
    return value if value in (LIVE_OPENED, FIRST_DEPOSIT, OFF) else OFF


def _why_not(account: TradingAccount, svc) -> str:
    """An empty string when this demo account may be removed, otherwise the reason it stays."""
    from trading.models import ContestEntry
    if account.kind != TradingAccount.Kind.DEMO or account.status != TradingAccount.Status.ACTIVE:
        return "not an active demo account"
    if account.backend != svc.backend:
        return f"it lives on the {account.backend} backend"
    mapping = GroupMapping.objects.filter(group=account.group).first()
    if mapping is None or mapping.kind != "demo":
        return "its group is not mapped as a demo group"
    info = svc.user_info(account.login)
    if info is None:
        return None                                  # already gone on MT5: only the CRM record needs closing
    if info.group != account.group.name:
        return f"MT5 now holds it in another group ({info.group})"
    if ContestEntry.objects.filter(account=account).exists():
        return "it is in a competition"
    return ""


def remove_demo_accounts(client: Client, *, actor=None, request=None, reason: str = "") -> list[int]:
    """Remove the client's demo accounts. Returns the logins removed. Never raises: a problem is logged and the account is kept."""
    removed = []
    demos = list(client.accounts.filter(kind=TradingAccount.Kind.DEMO, status=TradingAccount.Status.ACTIVE).select_related("group"))
    if not demos:
        return removed
    try:
        with get_manager_service() as svc:
            for account in demos:
                try:
                    why = _why_not(account, svc)
                    if why:
                        log("demo_account_kept", actor=actor, client=client, account=account, request=request, detail=f"{account.login} kept: {why}"[:250])
                        continue
                    if why is not None:
                        svc.delete_account(account.login)
                    account.status = TradingAccount.Status.DISABLED
                    account.save(update_fields=["status"])
                    log("demo_account_removed", actor=actor, client=client, account=account, request=request, detail=f"demo account {account.login} removed: {reason}"[:250])
                    removed.append(account.login)
                except ManagerServiceError as exc:
                    log("demo_account_kept", actor=actor, client=client, account=account, request=request, detail=f"{account.login} kept: MT5 said {exc}"[:250])
    except ManagerServiceError as exc:
        log("demo_account_kept", actor=actor, client=client, request=request, detail=f"demo cleanup stopped: {exc}"[:250])
    return removed
