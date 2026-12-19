"""The LP coverage accounts, read only, with the investor password.

The accounts are listed in .env, one block each (numbers 1 to 9):

    COVERAGE_1_NAME=...  COVERAGE_1_SERVER=...  COVERAGE_1_LOGIN=...  COVERAGE_1_INVESTOR_PASSWORD=...
    COVERAGE_TERMINAL_PATH=C:\\Program Files\\MetaTrader 5\\terminal64.exe     (once)

The CRM logs in to them one after another through the MT5 desktop terminal on the server (the `MetaTrader5` pip package) and only LOOKS: account
figures, open positions and the deals of some days. An investor password cannot trade; read() also says when the login it was given is not an investor
login, so a master password put there by mistake is noticed. Passwords are never printed, logged or put in an error text.
"""

from __future__ import annotations

import calendar
import os
import re
import threading
import time as time_module
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

LOCK = threading.Lock()            # one terminal, one login at a time
MAX_ACCOUNTS = 9
DEAL_BUY, DEAL_SELL, DEAL_BALANCE, DEAL_CREDIT = 0, 1, 2, 3
CREDIT_TYPES = (3, 20)                # credit given or taken back: moves the credit, not the balance
INIT_TIMEOUT_MS = 30000


GLUED = re.compile(r"\s*(COVERAGE_\d+_[A-Z_]+)=(\S*)")


def _unglued(environ=None) -> tuple[dict, list[str]]:
    """The settings, with one mistake repaired: a line added to .env after a last line that had no line break (Add-Content does that) sticks to the end of it, so
    COVERAGE_TERMINAL_PATH=C:/.../terminal64.exeCOVERAGE_4_OPENING=2026-09-01:20713 is ONE setting and MT5 is started from a path that does not exist.
    The stuck-on settings are cut off the path and used as their own. Returns (settings, the names that were stuck on)."""
    env = dict(os.environ if environ is None else environ)
    stuck = []
    for key in [k for k in env if k.startswith("COVERAGE_")]:
        value = env.get(key) or ""
        cut = re.search(r"COVERAGE_\d+_[A-Z_]+=", value)
        if cut and cut.start() > 0:
            env[key] = value[:cut.start()].strip()
            for name, val in GLUED.findall(value[cut.start():]):
                env.setdefault(name, val)
                stuck.append(name)
    return env, stuck


def configured(environ=None) -> tuple[list[dict], list[str]]:
    """([{"n", "name", "server", "login", "password"}], problems). A block with one line missing is a problem, not an account."""
    env, stuck = _unglued(environ)
    accounts, problems = [], []
    if stuck:
        problems.append(f"In .env {', '.join(stuck)} sits on the same line as another setting: it is used, but put each setting on its own line.")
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
        given = (env.get(f"COVERAGE_{n}_SERVER_UTC_OFFSET") or "").strip()                 # optional: hours the server clock is ahead of UTC
        opening, opening_time = None, None
        text = (env.get(f"COVERAGE_{n}_OPENING") or "").strip()      # optional: "2026-09-01:20713" = the balance at the start of that day; "2026-11-05 14:56:115082.67" = the balance after that minute
        if text:
            m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2}))?\s*:\s*(-?[\d.,]+)", text)
            try:
                if not m:
                    raise ValueError(text)
                opening = (date.fromisoformat(m.group(1)), float(m.group(4).replace(",", "")))
                if m.group(2) is not None:
                    opening_time = time(int(m.group(2)), int(m.group(3)))
            except ValueError:
                opening = opening_time = None
                problems.append(f"COVERAGE_{n}_OPENING must look like 2026-09-01:20713 (the balance at the start of that day) or 2026-11-05 14:56:115082.67 (the balance right after that minute)")
        accounts.append({"n": n, "name": keys["NAME"] or f"Coverage {n}", "server": keys["SERVER"], "login": int(keys["LOGIN"]), "password": keys["INVESTOR_PASSWORD"],
                         "utc_offset": int(given) if given.lstrip("+-").isdigit() else None, "opening": opening, "opening_time": opening_time})
    return accounts, problems


def opening_moment(acct: dict) -> tuple[int, str] | None:
    """(the moment the opening set in .env counts from, its label) on the server's clock. A day alone is the start of that day; with HH:MM it is the end of that minute:
    the balance AFTER the money that came in at that minute (so that deposit is the opening, not a deposit on top of it)."""
    o = acct.get("opening")
    if not o:
        return None
    at = acct.get("opening_time")
    if at is None:
        return calendar.timegm(datetime.combine(o[0], time.min).timetuple()), o[0].isoformat()
    return calendar.timegm(datetime.combine(o[0], at).timetuple()) + 60, f"{o[0].isoformat()} {at.strftime('%H:%M')}"


def terminal_path(environ=None) -> str:
    return (_unglued(environ)[0].get("COVERAGE_TERMINAL_PATH") or "").strip()


def _clean(text: str, password: str) -> str:
    return str(text).replace(password, "***") if password else str(text)


def cents(v) -> float:
    """One amount of a deal in whole cents. MT5 books every deal in cents (SCOPE's 1,404 deals with a fraction of a cent add up to its balance only this way), so every
    figure is worked out from cents, whichever page it is for."""
    return float(Decimal(str(round(float(v or 0), 2))))


def _moves_balance(deal_type: int) -> bool:
    return deal_type not in CREDIT_TYPES


def server_utc_offset(api, acct: dict | None = None, environ=None) -> tuple[int | None, str]:
    """(hours the server clock is ahead of UTC, where that came from). COVERAGE_n_SERVER_UTC_OFFSET in .env wins; else it is worked out from the newest
    quote of the first symbol when that quote is fresh (under 3 hours old, so not a weekend); else (None, "unknown")."""
    env = os.environ if environ is None else environ
    if acct and acct.get("utc_offset") is not None:
        return acct["utc_offset"], ".env"
    try:
        symbols = api.symbols_get() or ()
        tick = api.symbol_info_tick(symbols[0].name) if symbols else None
        if tick is not None:
            diff = tick.time - time_module.time()
            if abs(diff) < 3 * 3600 + 14 * 3600:
                hours = round(diff / 3600)
                if abs(diff - hours * 3600) < 3 * 3600 and abs(hours) <= 14:
                    return hours, "quote"
    except Exception:
        pass
    return None, "unknown"


def read(acct: dict, start: date, end: date, api=None, path: str = "") -> dict:
    """One account's figures from MT5. Never raises: {"ok": False, "error": ...} when it could not be read. `api` is the MetaTrader5 module.

    The days are whole days on the SERVER's clock (start 00:00 to end 23:59:59). Besides the account now and its open positions it gives the closed
    trades of the days, the money moved, and the balance at the start and at the end of the days, worked out from the balance now and the deals
    (balance at the end = balance now - what every deal after the days moved; balance at the start = that - what the days moved)."""
    out = {"n": acct["n"], "name": acct["name"], "login": acct["login"], "server": acct["server"], "ok": False, "error": ""}
    if api is None:
        try:
            import MetaTrader5 as api                  # noqa: N813 (the package name)
        except ImportError:
            out["error"] = "The MetaTrader5 package is not installed (pip install MetaTrader5)."
            return out
    with LOCK:
        try:
            if not (api.initialize(path=path, timeout=INIT_TIMEOUT_MS) if path else api.initialize(timeout=INIT_TIMEOUT_MS)):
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
                       investor=not bool(info.trade_allowed), read_at=int(time_module.time()))
            out["server_utc_offset"], out["server_utc_offset_from"] = server_utc_offset(api, acct)
            positions = api.positions_get() or ()
            out["positions"] = {"count": len(positions), "lots": round(sum(p.volume for p in positions), 2), "swap": round(sum(p.swap for p in positions), 2),
                                "profit": round(sum(p.profit for p in positions), 2)}
            first = calendar.timegm(datetime.combine(start, time.min).timetuple())             # server-clock seconds, like deal.time
            last = calendar.timegm((datetime.combine(end + timedelta(days=1), time.min)).timetuple()) - 1
            set_open = acct.get("opening")                                                    # (day, balance that counts from that moment), from .env
            moment = opening_moment(acct)
            set_first = moment[0] if moment else None
            applied = bool(moment) and last >= set_first                                      # the opening counts when the days reach it: everything before it is not ours
            if applied:
                first = max(first, set_first)                                                 # days that start before it start at it
            fetch_from = min(start, set_open[0]) if set_open else start
            deals = api.history_deals_get(datetime.combine(fetch_from - timedelta(days=1), time.min), datetime.now() + timedelta(days=3))     # a day early: the deals are cut by `first` below, whatever time zone this PC is in
            if deals is None:
                out["error"] = f"Deals could not be read: {api.last_error()}"
                out["ok"] = False
                return out
            trade = {"deals": 0, "lots": 0.0, "profit": 0.0, "swap": 0.0, "commission": 0.0, "fee": 0.0}
            money = {"deposits": 0.0, "withdrawals": 0.0, "credit": 0.0, "other": 0.0}
            in_days = after = since_set = 0.0
            for d in deals:
                profit, swap, commission, fee = cents(d.profit), cents(d.swap), cents(d.commission), cents(d.fee)
                moved = (profit + swap + commission + fee) if _moves_balance(d.type) else 0.0
                if set_first is not None and d.time >= set_first:
                    since_set += moved
                if d.time > last:
                    after += moved
                    continue
                if d.time < first:
                    continue
                in_days += moved
                if d.type in (DEAL_BUY, DEAL_SELL):
                    trade["deals"] += 1
                    trade["lots"] += d.volume
                    trade["profit"] += profit
                    trade["swap"] += swap
                    trade["commission"] += commission
                    trade["fee"] += fee
                elif d.type == DEAL_BALANCE:
                    money["deposits" if profit >= 0 else "withdrawals"] += abs(profit)
                elif d.type in CREDIT_TYPES:
                    money["credit"] += profit
                else:
                    money["other"] += profit + swap + commission + fee
            out["trade"] = {k: round(v, 2) for k, v in trade.items()}
            out["money"] = {k: round(v, 2) for k, v in money.items()}
            out["net_result"] = round(trade["profit"] + trade["swap"] + trade["commission"] + trade["fee"], 2)
            out["closing_balance"] = round(out["balance"] - after, 2)
            out["opening_balance"] = round(out["closing_balance"] - in_days, 2)
            out["window"] = {"first": first, "last": last}
            out["excluded"], out["opening_set"] = 0.0, None
            if set_open:
                # the money that was on the account before that day and is not ours to count (for example old FIFO money): everything after it is moved by the same amount
                out["opening_set"] = {"day": moment[1], "amount": set_open[1], "applied": applied}
                if applied:
                    out["excluded"] = round((out["balance"] - since_set) - set_open[1], 2)
                    out["opening_balance"] = round(out["opening_balance"] - out["excluded"], 2)
                    out["closing_balance"] = round(out["closing_balance"] - out["excluded"], 2)
        except Exception as exc:                        # the terminal can fail in many ways; the answer is the same: not read
            out["ok"] = False
            out["error"] = _clean(f"{type(exc).__name__}: {exc}", acct["password"])
        finally:
            try:
                api.shutdown()
            except Exception:
                pass
    return out


def fetch_deals(acct: dict, start: date, end: date, api=None, path: str = "") -> dict:
    """Every deal of one coverage account for the server days start..end (00:00 of the first to 23:59:59 of the last, on the server's clock), read only.
    {"ok": True, "deals": [{...}], "currency", "server_utc_offset"} or {"ok": False, "error": ...}: never raises, never holds a password in the error."""
    out = {"n": acct["n"], "name": acct["name"], "login": acct["login"], "server": acct["server"], "ok": False, "error": "", "deals": []}
    if api is None:
        try:
            import MetaTrader5 as api                  # noqa: N813 (the package name)
        except ImportError:
            out["error"] = "The MetaTrader5 package is not installed (pip install MetaTrader5)."
            return out
    with LOCK:
        try:
            if not (api.initialize(path=path, timeout=INIT_TIMEOUT_MS) if path else api.initialize(timeout=INIT_TIMEOUT_MS)):
                out["error"] = f"The MT5 terminal did not start: {api.last_error()}"
                return out
            if not api.login(acct["login"], password=acct["password"], server=acct["server"]):
                out["error"] = _clean(f"Login refused: {api.last_error()}", acct["password"])
                return out
            info = api.account_info()
            if info is None:
                out["error"] = f"No account information: {api.last_error()}"
                return out
            first = calendar.timegm(datetime.combine(start, time.min).timetuple())
            last = calendar.timegm(datetime.combine(end + timedelta(days=1), time.min).timetuple()) - 1
            set_open = acct.get("opening")                                                    # (day, balance that counts from that moment), from .env
            moment = opening_moment(acct)
            set_first = moment[0] if moment else None
            applied = bool(moment) and last >= set_first                                      # the opening counts when the days reach it: everything before it is not ours
            if applied:
                first = max(first, set_first)                                                 # days that start before it start at it
            fetch_from = min(start, set_open[0]) if set_open else start
            deals = api.history_deals_get(datetime.combine(fetch_from - timedelta(days=1), time.min), datetime.now() + timedelta(days=3))   # up to now: the balance at the start is worked out backwards from the balance now
            if deals is None:
                out["error"] = f"Deals could not be read: {api.last_error()}"
                return out
            zero = Decimal("0.00")
            money = lambda v: Decimal(str(round(float(v or 0), 2))).quantize(Decimal("0.01"))      # noqa: E731  every figure in whole cents, so the sums are exact
            after = in_days = since_set = deposits = withdrawals = other = zero
            for d in deals:
                fee = money(getattr(d, "fee", 0))
                moved = (money(d.profit) + money(d.swap) + money(d.commission) + fee) if _moves_balance(d.type) else zero
                if set_first is not None and d.time >= set_first:
                    since_set += moved
                if d.time > last:
                    after += moved
                    continue
                if d.time < first:
                    continue
                in_days += moved
                if d.type == DEAL_BALANCE:
                    deposits += money(d.profit) if d.profit >= 0 else zero
                    withdrawals += -money(d.profit) if d.profit < 0 else zero
                    other += money(d.swap) + money(d.commission) + fee
                elif d.type not in (DEAL_BUY, DEAL_SELL) and _moves_balance(d.type):
                    other += moved
                out["deals"].append({"ticket": int(d.ticket), "position_id": int(getattr(d, "position_id", 0) or 0), "time": int(d.time), "type": int(d.type),
                                     "symbol": str(getattr(d, "symbol", "") or ""), "volume": float(d.volume), "price": float(getattr(d, "price", 0) or 0),
                                     "profit": float(money(d.profit)), "swap": float(money(d.swap)), "commission": float(money(d.commission)),
                                     "fee": float(fee), "comment": str(getattr(d, "comment", "") or "")[:120],
                                     "external_id": str(getattr(d, "external_id", "") or "")[:80]})
            balance = money(info.balance)
            closing = balance - after
            opening = closing - in_days
            excluded = zero
            if set_open and applied:                              # money that was there before that moment and is not ours to count (for example old FIFO money)
                excluded = (balance - since_set) - money(set_open[1])
                opening, closing = opening - excluded, closing - excluded
            out["balances"] = {"balance_now": str(balance), "opening": str(opening), "closing": str(closing), "deposits": str(deposits), "withdrawals": str(withdrawals),
                               "other": str(other), "excluded": str(excluded),
                               "opening_set": ({"day": moment[1], "amount": set_open[1], "applied": applied} if set_open else None)}
            out.update(ok=True, currency=str(info.currency), server_utc_offset=server_utc_offset(api, acct)[0])
        except Exception as exc:
            out["ok"] = False
            out["deals"] = []
            out["error"] = _clean(f"{type(exc).__name__}: {exc}", acct["password"])
        finally:
            try:
                api.shutdown()
            except Exception:
                pass
    return out


def _clock(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def history_check(acct: dict, start: date, days: int = 3, api=None, path: str = "") -> dict:
    """Is the balance at the start of `start` right for this account? Reads the WHOLE deal history (read only) and says: when the account's first deal was, whether the
    deals add up to the balance now (if not, MT5 did not give the whole history and an opening balance worked out from it cannot be trusted), the balance at the
    end of each of the first days, how much was closed before `start`, and how much was closed from `start` on by trades that were opened before it
    (those are the "old trades" a start date does not remove). Times are on the server's clock. Never raises."""
    out = {"n": acct["n"], "name": acct["name"], "login": acct["login"], "server": acct["server"], "ok": False, "error": ""}
    if api is None:
        try:
            import MetaTrader5 as api                  # noqa: N813
        except ImportError:
            out["error"] = "The MetaTrader5 package is not installed (pip install MetaTrader5)."
            return out
    with LOCK:
        try:
            if not (api.initialize(path=path, timeout=INIT_TIMEOUT_MS) if path else api.initialize(timeout=INIT_TIMEOUT_MS)):
                out["error"] = f"The MT5 terminal did not start: {api.last_error()}"
                return out
            if not api.login(acct["login"], password=acct["password"], server=acct["server"]):
                out["error"] = _clean(f"Login refused: {api.last_error()}", acct["password"])
                return out
            info = api.account_info()
            if info is None:
                out["error"] = f"No account information: {api.last_error()}"
                return out
            deals = api.history_deals_get(datetime(2000, 1, 1), datetime.now() + timedelta(days=3))
            if deals is None:
                out["error"] = f"Deals could not be read: {api.last_error()}"
                return out
            balance = float(info.balance)
            first = calendar.timegm(datetime.combine(start, time.min).timetuple())
            moves = lambda d: (cents(d.profit) + cents(d.swap) + cents(d.commission) + cents(d.fee)) if _moves_balance(d.type) else 0.0       # noqa: E731
            opened = {}                                                  # position id -> time of its first opening deal
            for d in deals:
                if getattr(d, "entry", None) == 0 and getattr(d, "position_id", 0):
                    opened[d.position_id] = min(d.time, opened.get(d.position_id, d.time))
            trades = [d for d in deals if d.type in (DEAL_BUY, DEAL_SELL)]
            closing = [d for d in trades if getattr(d, "entry", 1) != 0]
            before = [d for d in closing if d.time < first]
            carried = [d for d in closing if d.time >= first and getattr(d, "position_id", 0) in opened and opened[d.position_id] < first]
            walk = sum(moves(d) for d in deals)
            walk_exact = sum((d.profit + d.swap + d.commission + d.fee) for d in deals if _moves_balance(d.type))          # the deals added with their fractions of a cent
            subcent = sum(1 for d in deals if _moves_balance(d.type) and any(abs(float(v or 0) * 100 - round(float(v or 0) * 100)) > 1e-6 for v in (d.profit, d.swap, d.commission, getattr(d, "fee", 0))))
            first_money = next((d for d in sorted(deals, key=lambda x: x.time) if d.type == DEAL_BALANCE), None)
            ends = []
            for i in range(max(days, 1)):
                day = start + timedelta(days=i)
                last = calendar.timegm(datetime.combine(day + timedelta(days=1), time.min).timetuple()) - 1
                ends.append({"day": day.isoformat(), "balance": round(balance - sum(moves(d) for d in deals if d.time > last), 2)})
            total = lambda ds, k: round(sum(getattr(d, k) for d in ds), 2)       # noqa: E731
            out.update(ok=True, currency=str(info.currency), balance=balance, deals=len(deals), trades=len(trades),
                       first_deal=_clock(min(d.time for d in deals)) if deals else None,
                       first_money=({"time": _clock(first_money.time), "amount": round(first_money.profit, 2)} if first_money else None),
                       walk=round(walk, 2), gap=round(balance - walk, 2), complete=abs(balance - walk) < 0.01,
                       gap_exact=round(balance - walk_exact, 2), subcent=subcent,
                       balance_before=round(balance - sum(moves(d) for d in deals if d.time >= first), 2), day_ends=ends,
                       before={"trades": len(before), **{k: total(before, k) for k in ("volume", "profit", "swap", "commission")}},
                       carried={"trades": len(carried), **{k: total(carried, k) for k in ("volume", "profit", "swap", "commission")}})
        except Exception as exc:
            out["ok"] = False
            out["error"] = _clean(f"{type(exc).__name__}: {exc}", acct["password"])
        finally:
            try:
                api.shutdown()
            except Exception:
                pass
    return out


def money_entries(acct: dict, api=None, path: str = "") -> dict:
    """Every entry of the account that is not a buy/sell trade (deposit, withdrawal, credit, charge, correction), oldest first, each with the balance right after it
    and the balance of the account just after the trades of that moment, plus the balance at the start of every month. Read only, whole history. Times are the
    server's clock. Never raises."""
    out = {"n": acct["n"], "name": acct["name"], "login": acct["login"], "server": acct["server"], "ok": False, "error": "", "entries": []}
    if api is None:
        try:
            import MetaTrader5 as api                  # noqa: N813
        except ImportError:
            out["error"] = "The MetaTrader5 package is not installed (pip install MetaTrader5)."
            return out
    with LOCK:
        try:
            if not (api.initialize(path=path, timeout=INIT_TIMEOUT_MS) if path else api.initialize(timeout=INIT_TIMEOUT_MS)):
                out["error"] = f"The MT5 terminal did not start: {api.last_error()}"
                return out
            if not api.login(acct["login"], password=acct["password"], server=acct["server"]):
                out["error"] = _clean(f"Login refused: {api.last_error()}", acct["password"])
                return out
            info = api.account_info()
            if info is None:
                out["error"] = f"No account information: {api.last_error()}"
                return out
            deals = api.history_deals_get(datetime(2000, 1, 1), datetime.now() + timedelta(days=3))
            if deals is None:
                out["error"] = f"Deals could not be read: {api.last_error()}"
                return out
            run = Decimal("0")
            entries, months, seen = [], [], set()
            for d in sorted(deals, key=lambda x: (x.time, getattr(x, "ticket", 0))):
                month = _clock(d.time)[:7]
                if month not in seen:
                    seen.add(month)
                    months.append({"month": month, "balance": str(run.quantize(Decimal("0.01")))})
                if _moves_balance(d.type):
                    run += Decimal(str(d.profit)) + Decimal(str(d.swap)) + Decimal(str(d.commission)) + Decimal(str(d.fee))
                if d.type not in (DEAL_BUY, DEAL_SELL):
                    entries.append({"time": _clock(d.time), "type": int(d.type), "amount": str(Decimal(str(d.profit)).quantize(Decimal("0.01"))),
                                    "credit": d.type in CREDIT_TYPES, "comment": _clean(str(getattr(d, "comment", "") or "")[:40], acct["password"]),
                                    "after": str(run.quantize(Decimal("0.01")))})
            out.update(ok=True, currency=str(info.currency), balance=str(Decimal(str(info.balance)).quantize(Decimal("0.01"))), walk=str(run.quantize(Decimal("0.01"))),
                       entries=entries, months=months, deals=len(deals))
        except Exception as exc:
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
