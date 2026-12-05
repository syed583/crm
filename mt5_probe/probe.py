"""Read-only probe of an MT5 server through the Manager API.

Only ``Connect``, ``Disconnect`` and the ``*Request*`` / ``*Get*`` read methods
are called. Nothing is created, updated or deleted. The exact list of methods
used is in ``READ_ONLY_METHODS`` and is written into the result document so
anyone can check the claim.

Personal data (names, emails, phone numbers, IPs) is read by the SDK but never
copied into the output. The output holds group names, counts, totals and the
field names the server returned.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import ProbeConfig

READ_ONLY_METHODS = (
    "Connect",
    "TimeServer",
    "NetworkServer",
    "GroupRequestArray",   # all groups the manager may see
    "UserRequestByGroup",  # user records per group (server request; gives logins and count)
    "UserAccountRequestByLogins",  # balance / equity / margin per login
    "PositionRequestByGroup",      # open positions per group
    "Disconnect",
)


class ProbeError(RuntimeError):
    """A readable failure. ``code`` is the process exit code."""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class GroupSummary:
    name: str
    currency: str | None
    company: str | None
    demo_leverage: int | None
    margin_call: float | None
    margin_stop_out: float | None
    permissions_flags: int | None
    account_count: int
    accounts_sampled: int
    balance_total: float
    credit_total: float
    equity_total: float
    open_positions: int
    accounts_with_open_positions: int


@dataclass
class ProbeResult:
    verified: bool
    started_at: str
    finished_at: str
    server_time: str | None
    network_server: str | None
    groups: list[GroupSummary] = field(default_factory=list)
    field_names: dict[str, list[str]] = field(default_factory=dict)
    read_only_methods: tuple[str, ...] = READ_ONLY_METHODS
    notes: list[str] = field(default_factory=list)

    @property
    def total_accounts(self) -> int:
        return sum(g.account_count for g in self.groups)


def public_fields(obj: Any) -> list[str]:
    """Names of non-callable public attributes on an SDK object."""
    names: list[str] = []
    for name in dir(obj):
        if name.startswith("_"):
            continue
        try:
            value = getattr(obj, name)
        except Exception:
            continue
        if callable(value):
            continue
        names.append(name)
    return names


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _as_list(value: Any) -> list[Any]:
    """SDK read methods return a list on success and False/None on failure."""
    if value is False or value is None:
        return []
    return list(value)


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _last_error(sdk_module: Any) -> str:
    try:
        code, retcode, text = sdk_module.LastError()
        return f"{text or 'unknown error'} (retcode {retcode}, {code})"
    except Exception:
        return "unknown error (LastError unavailable)"


def run_probe(
    config: ProbeConfig,
    sdk_module: Any,
    log: Callable[[str], None] = print,
) -> ProbeResult:
    """Connect, read groups/accounts/positions, disconnect.

    ``sdk_module`` is the imported ``MT5Manager`` module (or a test double with
    the same shape). Raises ProbeError on any failure.
    """
    started = _utc_now()
    api_cls = getattr(sdk_module, "ManagerAPI", None)
    if api_cls is None:
        raise ProbeError("SDK module has no ManagerAPI class.", code=3)

    manager = api_cls()
    pump_mode = 0  # no background data pumping; every read below asks the server directly
    log(f"Connecting to {config.server} as manager login (login number hidden) ...")
    ok = False
    try:
        ok = manager.Connect(config.server, config.login, config.password, pump_mode, config.timeout_ms)
    except Exception as exc:  # the SDK normally returns False rather than raising
        raise ProbeError(f"Connect raised an exception: {exc}", code=4) from exc
    if not ok:
        raise ProbeError(
            "Could not connect to the MT5 server: " + _last_error(sdk_module) + "\n"
            "Check MT5_MANAGER_SERVER (host:port), that this machine can reach it, "
            "and that the manager login/password are correct and the manager "
            "account has read rights.",
            code=4,
        )
    log("Connected.")

    result = ProbeResult(
        verified=False,
        started_at=started,
        finished_at="",
        server_time=None,
        network_server=None,
    )
    try:
        try:
            st = manager.TimeServer()
            result.server_time = str(st) if st not in (None, False) else None
        except Exception as exc:
            result.notes.append(f"TimeServer unavailable: {exc}")
        try:
            ns = manager.NetworkServer()
            result.network_server = str(ns) if ns else None
        except Exception as exc:
            result.notes.append(f"NetworkServer unavailable: {exc}")

        groups = _as_list(manager.GroupRequestArray("*"))
        if not groups:
            raise ProbeError(
                "Connected, but the server returned no groups: " + _last_error(sdk_module) + "\n"
                "The manager account may lack rights to any group. Ask the MT5 "
                "hosting provider to grant read access to the client groups.",
                code=5,
            )
        result.field_names["group"] = public_fields(groups[0])
        log(f"Server returned {len(groups)} group(s).")

        for grp in groups:
            name = str(_attr(grp, "Group", ""))
            # UserRequestByGroup asks the server. (UserLogins only reads the SDK's
            # local cache, which is empty without data pumping, and reports
            # "Not found" for every group.) An empty/False answer means no accounts.
            users = _as_list(manager.UserRequestByGroup(name))
            if users and "user" not in result.field_names:
                result.field_names["user"] = public_fields(users[0])
            logins = [int(_attr(u, "Login", 0) or 0) for u in users]
            summary = GroupSummary(
                name=name,
                currency=_attr(grp, "Currency"),
                company=_attr(grp, "Company"),
                demo_leverage=_attr(grp, "DemoLeverage"),
                margin_call=_attr(grp, "MarginCall"),
                margin_stop_out=_attr(grp, "MarginStopOut"),
                permissions_flags=_attr(grp, "PermissionsFlags"),
                account_count=len(logins),
                accounts_sampled=0,
                balance_total=0.0,
                credit_total=0.0,
                equity_total=0.0,
                open_positions=0,
                accounts_with_open_positions=0,
            )

            if logins:
                sample = logins[: config.max_accounts_per_group]
                accounts = _as_list(manager.UserAccountRequestByLogins(sample))
                if accounts and "account" not in result.field_names:
                    result.field_names["account"] = public_fields(accounts[0])
                summary.accounts_sampled = len(accounts)
                for acc in accounts:
                    summary.balance_total += float(_attr(acc, "Balance", 0.0) or 0.0)
                    summary.credit_total += float(_attr(acc, "Credit", 0.0) or 0.0)
                    summary.equity_total += float(_attr(acc, "Equity", 0.0) or 0.0)

                positions = _as_list(manager.PositionRequestByGroup(name))
                if positions and "position" not in result.field_names:
                    result.field_names["position"] = public_fields(positions[0])
                summary.open_positions = len(positions)
                summary.accounts_with_open_positions = len({_attr(p, "Login") for p in positions})

            result.groups.append(summary)
            log(f"  {name}: {summary.account_count} account(s), {summary.open_positions} open position(s)")

        if result.total_accounts == 0:
            result.notes.append(
                "The server returned groups but zero accounts in all of them. On a live "
                "server this usually means the manager login lacks rights to see users."
            )
        result.verified = True
        result.finished_at = _utc_now()
        return result
    finally:
        try:
            manager.Disconnect()
            log("Disconnected.")
        except Exception:
            pass
