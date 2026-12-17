"""Keep the CRM in step with the MT5 server by itself, reading only (never creating, changing or trading on MT5).

- Once a day: the group list. New MT5 groups are added CLOSED for new accounts; groups already in the CRM keep every setting
  (live/demo, product, leverage, open or closed). Their account and position counts are refreshed.
- Every run of the job loop (at most once a minute): balance, equity, credit and floating P/L of every active account the CRM knows.

Called by `manage.py run_jobs` (the STG-CRM-Jobs task, every 5 minutes); each part waits until it is due.
"""

from __future__ import annotations

import json
import time

from core.models import Setting

GROUPS_KEY = "mt5_groups_synced_at"
ACCOUNTS_KEY = "mt5_accounts_synced_at"
NEW_GROUPS_KEY = "mt5_new_groups"
GROUPS_EVERY = 24 * 3600
ACCOUNTS_EVERY = 60            # seconds: the job loop decides how often (run_jobs --every); never more than once a minute
RETRY_AFTER = 3600              # after a failed group check, try again in an hour, not every 5 minutes


def _due(key: str, every: int) -> bool:
    return time.time() - int(Setting.get(key) or 0) >= every


def new_groups_waiting() -> list[str]:
    """Groups found by the daily check that nobody has set up yet: no product chosen, or live/demo not chosen."""
    from .models import GroupMapping
    try:
        names = json.loads(Setting.get(NEW_GROUPS_KEY) or "[]")
    except ValueError:
        return []
    rows = GroupMapping.objects.filter(group__name__in=names, group__present_in_last_import=True).select_related("group")
    waiting = {m.group.name for m in rows if not m.is_mapped}
    return [n for n in names if n in waiting]


def sync_groups(force: bool = False, fetch=None) -> str:
    from .importer import ImportError_, fetch_live, import_groups, record_failure
    from .manager_service import using_fake_backend
    from .models import MT5Group
    if not force and not _due(GROUPS_KEY, GROUPS_EVERY):
        return "checked today already"
    if fetch is None:
        if using_fake_backend():
            return "test mode (CRM_MT5_FAKE=1): skipped"
        fetch = lambda: fetch_live(write_docs=False)       # noqa: E731
    try:
        data = fetch()
    except ImportError_ as exc:
        record_failure("live", str(exc))
        Setting.set(GROUPS_KEY, str(int(time.time()) - GROUPS_EVERY + RETRY_AFTER))
        return f"could not read MT5, will try again in an hour: {exc}"
    before = set(MT5Group.objects.values_list("name", flat=True))
    run = import_groups(data, "live")
    found = sorted({g["name"] for g in data.get("groups", [])} - before)
    note = f" New: {', '.join(found)}." if found else ""
    try:
        from .automap import auto_map_all
        chosen = auto_map_all()                   # every group not set up yet: name, then its accounts, then its symbols
        done = [c for c in chosen if c.product]
        if done:
            note += f" Set up automatically (closed for new accounts): {len(done)} group(s)."
    except Exception as exc:                      # MT5 not reachable: tried again at the next daily check
        note += f" Automatic set-up waits for MT5 ({type(exc).__name__})."
    Setting.set(GROUPS_KEY, str(int(time.time())))
    return run.message + note


def sync_accounts(force: bool = False) -> str:
    from django.utils import timezone

    from clients.models import TradingAccount
    from .manager_service import ManagerServiceError, get_manager_service
    if not force and not _due(ACCOUNTS_KEY, ACCOUNTS_EVERY):
        return "refreshed less than a minute ago"
    accounts = list(TradingAccount.objects.filter(status=TradingAccount.Status.ACTIVE))
    if not accounts:
        Setting.set(ACCOUNTS_KEY, str(int(time.time())))
        return "no accounts"
    try:
        with get_manager_service() as svc:
            mine = [a for a in accounts if a.backend == svc.backend]
            states = svc.account_states([a.login for a in mine])
    except ManagerServiceError as exc:
        return f"could not read MT5: {exc}"
    now, changed = timezone.now(), []
    for a in mine:
        st = states.get(a.login)
        if st is None:
            continue
        a.last_balance, a.last_equity, a.last_credit, a.last_profit, a.last_synced_at = st.balance, st.equity, st.credit, st.profit, now
        changed.append(a)
    TradingAccount.objects.bulk_update(changed, ["last_balance", "last_equity", "last_credit", "last_profit", "last_synced_at"], batch_size=200)
    Setting.set(ACCOUNTS_KEY, str(int(time.time())))
    missing = len(mine) - len(changed)
    return f"{len(changed)} account(s) refreshed" + (f", {missing} not found on the server" if missing else "")
