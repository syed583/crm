"""The LP coverage accounts, read only, with the investor password.

The accounts are listed in .env, one block each (numbers 1 to 9):

    COVERAGE_1_NAME=...  COVERAGE_1_SERVER=...  COVERAGE_1_LOGIN=...  COVERAGE_1_INVESTOR_PASSWORD=...
    COVERAGE_TERMINAL_PATH=C:\\Program Files\\MetaTrader 5\\terminal64.exe     (once)

The CRM logs in to them one after another through the MT5 desktop terminal on the server (the `MetaTrader5` pip package) and only LOOKS: account
figures, open positions and the deals of some days. An investor password cannot trade; read() also says when the login it was given is not an investor
login, so a master password put there by mistake is noticed. Passwords are never printed, logged or put in an error text.
"""

from __future__ import annotations

import os
import threading
from datetime import date, datetime, time, timedelta

LOCK = threading.Lock()            # one terminal, one login at a time
MAX_ACCOUNTS = 9
DEAL_BUY, DEAL_SELL, DEAL_BALANCE, DEAL_CREDIT = 0, 1, 2, 3


def configured(environ=None) -> tuple[list[dict], list[str]]:
    """([{"n", "name", "server", "login", "password"}], problems). A block with one line missing is a problem, not an account."""
    env = os.environ if environ is None else environ
    accounts, problems = [], []
    for n in range(1, MAX_ACCOUNTS + 1):
        keys = {k: (env.get(f"COVERAGE_{n}_{k}") or "").strip() for k in ("NAME", "SERVER", "LOGIN", "INVESTOR_PASSWORD")}
        if not any(keys.values()):
            continue
        missing = [k for k, v in keys.items() if not v and k != "NAME"]
        if missing:
            problems.append(f"COVERAGE_{n}: missing {', '.join('COVERAGE_%d_%s' % (n, m) for m in missing)}")
            continue
        if not keys["LOGIN"].isdigit():
            problems.append(f"COVERAGE_{n}_LOGIN must be the account number (digits only)")
            continue
        accounts.append({"n": n, "name": keys["NAME"] or f"Coverage {n}", "server": keys["SERVER"], "login": int(keys["LOGIN"]), "password": keys["INVESTOR_PASSWORD"]})
    return accounts, problems


def terminal_path(environ=None) -> str:
    return ((os.environ if environ is None else environ).get("COVERAGE_TERMINAL_PATH") or "").strip()


def _clean(text: str, password: str) -> str:
    return str(text).replace(password, "***") if password else str(text)


def read(acct: dict, start: date, end: date, api=None, path: str = "") -> dict:
    """One account's figures from MT5. Never raises: {"ok": False, "error": ...} when it could not be read. `api` is the MetaTrader5 module."""
    out = {"n": acct["n"], "name": acct["name"], "login": acct["login"], "server": acct["server"], "ok": False, "error": ""}
    if api is None:
        try:
            import MetaTrader5 as api                  # noqa: N813 (the package name)
        except ImportError:
            out["error"] = "The MetaTrader5 package is not installed (pip install MetaTrader5)."
            return out
    with LOCK:
        try:
            if not (api.initialize(path=path) if path else api.initialize()):
                out["error"] = f"The MT5 terminal did not start: {api.last_error()}"
                return out
            if not api.login(acct["login"], password=acct["password"], server=acct["server"]):
                out["error"] = _clean(f"Login refused: {api.last_error()}", acct["password"])
                return out
            info = api.account_info()
            if info is None:
                out["error"] = f"No account information: {api.last_error()}"
                return out
            out.update(ok=True, logged_in=int(info.login), server_name=str(info.server), currency=str(info.currency), balance=float(info.balance),
                       equity=float(info.equity), floating=float(info.profit), credit=float(info.credit), margin=float(info.margin),
                       investor=not bool(info.trade_allowed))
            positions = api.positions_get() or ()
            out["positions"] = {"count": len(positions), "lots": round(sum(p.volume for p in positions), 2), "swap": round(sum(p.swap for p in positions), 2),
                                "profit": round(sum(p.profit for p in positions), 2)}
            frm = datetime.combine(start, time.min)
            to = datetime.combine(end + timedelta(days=1), time.min) - timedelta(seconds=1)
            deals = api.history_deals_get(frm, to)
            if deals is None:
                out["error"] = f"Deals could not be read: {api.last_error()}"
                out["ok"] = False
                return out
            trade = {"deals": 0, "lots": 0.0, "profit": 0.0, "swap": 0.0, "commission": 0.0, "fee": 0.0}
            money = {"deposits": 0.0, "withdrawals": 0.0, "credit": 0.0, "other": 0.0}
            for d in deals:
                if d.type in (DEAL_BUY, DEAL_SELL):
                    trade["deals"] += 1
                    trade["lots"] += d.volume
                    trade["profit"] += d.profit
                    trade["swap"] += d.swap
                    trade["commission"] += d.commission
                    trade["fee"] += d.fee
                elif d.type == DEAL_BALANCE:
                    money["deposits" if d.profit >= 0 else "withdrawals"] += abs(d.profit)
                elif d.type == DEAL_CREDIT:
                    money["credit"] += d.profit
                else:
                    money["other"] += d.profit + d.swap + d.commission + d.fee
            out["trade"] = {k: round(v, 2) for k, v in trade.items()}
            out["money"] = {k: round(v, 2) for k, v in money.items()}
        except Exception as exc:                        # the terminal can fail in many ways; the answer is the same: not read
            out["ok"] = False
            out["error"] = _clean(f"{type(exc).__name__}: {exc}", acct["password"])
        finally:
            try:
                api.shutdown()
            except Exception:
                pass
    return out


def read_all(start: date, end: date, api=None, environ=None) -> tuple[list[dict], list[str]]:
    accounts, problems = configured(environ)
    rows = [read(a, start, end, api=api, path=terminal_path(environ)) for a in accounts]
    rows.sort(key=lambda r: (r["name"].lower(), r["login"]))
    return rows, problems
