"""Reads liquidity-provider accounts from MetaTrader 5 terminals the owner already has open. Read-only.

Settings for each account n = 1..9 in .env: LPn_NAME, LPn_LOGIN, LPn_SERVER and LPn_TERMINAL (the path of that
terminal's terminal64.exe). The terminal is never started, logged in or switched to another account, and no order
function is ever called. The LP password is not used.
"""

from __future__ import annotations

import os
import subprocess
import threading
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone as dt_tz
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from mt5.instruments import lot_value, match_to, standard_lots, standard_sizes
from mt5.manager_service import ManagerServiceError, get_manager_service, using_fake_backend

from .models import LPSnapshot, LPStatement
from .symbolmap import load_overrides

_lock = threading.Lock()      # the MetaTrader5 library holds one connection per process
NOT_COSTS = {2, 3, 6}         # deal types that move money but are not a trading result: balance, credit, bonus


class LPError(RuntimeError):
    pass


def accounts() -> list[dict]:
    out = []
    for n in range(1, 10):
        login, path = os.environ.get(f"LP{n}_LOGIN", "").strip(), os.environ.get(f"LP{n}_TERMINAL", "").strip()
        if login and path:
            out.append({"name": os.environ.get(f"LP{n}_NAME", "").strip() or f"LP {n}", "login": login,
                        "server": os.environ.get(f"LP{n}_SERVER", "").strip(), "terminal": path})
    return out


def terminal_is_open(path: str) -> bool:
    """Checked first, because the library would otherwise start a terminal that is closed."""
    command = "Get-Process terminal64 -ErrorAction SilentlyContinue | ForEach-Object { $_.Path }"
    try:
        found = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    wanted = os.path.normcase(os.path.normpath(path))
    return any(os.path.normcase(os.path.normpath(line.strip())) == wanted for line in found.splitlines() if line.strip())


def read_account(cfg: dict, standard: dict, *, library=None, is_open=terminal_is_open, days: int = 35) -> int:
    """Store the account's current figures and its daily results. Returns the number of days written."""
    if library is None:
        try:
            import MetaTrader5 as library
        except ImportError as exc:
            raise LPError("the MetaTrader5 library is not installed") from exc
    if not is_open(cfg["terminal"]):
        raise LPError("its MetaTrader 5 terminal is not open")
    now = datetime.now(dt_tz.utc)
    first = now.date() - timedelta(days=days - 1)
    with _lock:
        if not library.initialize(cfg["terminal"], timeout=30000):
            raise LPError(f"the terminal did not answer {library.last_error()}")
        try:
            info, terminal = library.account_info(), library.terminal_info()
            if info is None or str(info.login) != cfg["login"] or (cfg["server"] and info.server.lower() != cfg["server"].lower()):
                raise LPError("the terminal is logged in to a different account")
            if terminal is not None and not terminal.connected:
                raise LPError("the terminal is not connected to its broker")
            positions = library.positions_get() or []
            deals = library.history_deals_get(datetime.combine(first, time.min, dt_tz.utc) - timedelta(days=1), now + timedelta(days=2))
            if deals is None:
                raise LPError(f"the history could not be read {library.last_error()}")
            offered = {s.name: lot_value(s.trade_contract_size, s.trade_calc_mode, s.trade_tick_size, s.trade_tick_value)
                       for s in (library.symbols_get() or [])}
            contracts = {}
            for name in {d.symbol for d in deals if d.type in (0, 1)} | {p.symbol for p in positions}:
                symbol = library.symbol_info(name)
                if symbol:
                    contracts[name] = lot_value(symbol.trade_contract_size, symbol.trade_calc_mode, symbol.trade_tick_size, symbol.trade_tick_value)
        finally:
            library.shutdown()      # closes our connection only; the terminal stays as it is

    per_day = defaultdict(lambda: {"lots": 0.0, "result": 0.0, "money": 0.0, "by": defaultdict(lambda: [0.0, 0.0])})
    for d in deals:
        day = datetime.fromtimestamp(d.time, dt_tz.utc).date()
        if day < first:
            continue
        row, amount = per_day[day], d.profit + d.swap + d.commission + d.fee
        if d.type in (0, 1):
            lots = standard_lots(d.symbol, d.volume, contracts.get(d.symbol), standard)
            row["lots"] += lots
            row["result"] += amount
            by = row["by"][match_to(d.symbol, standard)]
            by[0] += lots
            by[1] += amount
        elif d.type == 2:
            row["money"] += d.profit
        elif d.type not in NOT_COSTS:
            row["result"] += amount

    money = lambda x: Decimal(str(round(x, 2)))
    latest = max(per_day, default=now.date())
    with transaction.atomic():
        for day, row in per_day.items():
            values = {"lots": money(row["lots"]), "result": money(row["result"]), "money": money(row["money"]), "source": "terminal",
                      "by_symbol": {k: [round(v[0], 4), round(v[1], 2)] for k, v in row["by"].items()}}
            if day == latest:
                values["equity"] = money(info.equity)
            LPStatement.objects.update_or_create(lp_name=cfg["name"], day=day, defaults=values)
        held = [{"symbol": p.symbol, "instrument": match_to(p.symbol, standard), "side": "buy" if p.type == 0 else "sell", "lots": p.volume,
                 "standard_lots": round(standard_lots(p.symbol, p.volume, contracts.get(p.symbol), standard), 4), "profit": round(p.profit, 2)}
                for p in positions]
        LPSnapshot.objects.update_or_create(lp_name=cfg["name"], defaults={
            "login": cfg["login"], "balance": money(info.balance), "equity": money(info.equity), "floating": money(info.profit),
            "positions": held, "symbols": contracts, "offered": offered, "read_at": timezone.now(), "error": ""})
    return len(per_day)


def follow_rename(cfg: dict) -> None:
    """The same account under a new LP name keeps its history, so its lots are never counted under both names."""
    for old in LPSnapshot.objects.filter(login=cfg["login"]).exclude(lp_name=cfg["name"]):
        for row in LPStatement.objects.filter(lp_name=old.lp_name, source="terminal"):
            if LPStatement.objects.filter(lp_name=cfg["name"], day=row.day).exists():
                row.delete()
            else:
                row.lp_name = cfg["name"]
                row.save(update_fields=["lp_name"])
        old.delete()


def read_all(*, library=None, is_open=terminal_is_open) -> list[str]:
    """Read every LP account set up in .env. One line of outcome each."""
    if library is None and using_fake_backend():
        return []      # tests and the simulated server never touch a real terminal
    todo = accounts()
    if not todo:
        return []
    try:
        with get_manager_service() as svc:
            standard = standard_sizes(svc.contract_sizes())
    except ManagerServiceError as exc:
        return [f"not read, MT5 server unavailable: {exc}"]
    load_overrides()
    out = []
    for cfg in todo:
        follow_rename(cfg)
        try:
            out.append(f"{cfg['name']}: read, {read_account(cfg, standard, library=library, is_open=is_open)} day(s)")
        except LPError as exc:
            LPSnapshot.objects.update_or_create(lp_name=cfg["name"], defaults={"login": cfg["login"], "error": str(exc)[:200]})
            out.append(f"{cfg['name']}: {exc}")
    return out
