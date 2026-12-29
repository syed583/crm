"""The CRM's writes to MT5, kept in one place: create an account, reset a password, read a balance.

Two backends with the same interface:
- LiveManagerService: the real Manager API (mt5manager package), credentials from the environment.
- FakeManagerService: in-memory, for local development and tests. Chosen with CRM_MT5_FAKE=1.

Passwords are generated here, returned to the caller once, and never stored by the CRM.
"""

from __future__ import annotations

import os
import secrets
import string
from dataclasses import dataclass, replace

from django.conf import settings

from .instruments import lot_value

LETTERS_UP = string.ascii_uppercase
LETTERS_LOW = string.ascii_lowercase
DIGITS = string.digits
SYMBOLS = "!@#$%^&*-_=+"


class ManagerServiceError(RuntimeError):
    pass


TA_DEALER_POS_EXECUTE = 200   # a dealer filling a market trade for an account (not exposed by the Python enum)
MAX_PRICE_AGE = 60            # seconds; never fill a trade at an older price than this


def symbol_stem(name: str) -> str:
    """The instrument without the account-type ending: EURUSD.b and EURUSD.sc are both EURUSD."""
    return name.rsplit(".", 1)[0]


def pick_symbol(wanted: str, spec: tuple, available: dict) -> str:
    """The follower's name for the leader's symbol.

    spec is (contract size, profit currency) of the leader's symbol; available is {name: spec} the follower's group
    can trade (it should include its EURUSD, which shows the group's usual ending). Raises rather than guess.
    """
    if wanted in available:
        return wanted
    stem = symbol_stem(wanted)
    same = [n for n in available if symbol_stem(n) == stem]
    if not same:
        raise ManagerServiceError(f"The follower's account type has no {stem}")
    fit = [n for n in same if available[n] == spec]
    if not fit:
        raise ManagerServiceError(f"{stem} has a different contract size on the follower's account type (such as a cent account)")
    if len(fit) > 1:
        usual = {n[len("EURUSD"):] for n in available if symbol_stem(n) == "EURUSD"}
        if len(usual) == 1:
            ending = usual.pop()
            fit = [n for n in fit if n[len(stem):] == ending] or fit
    if len(fit) > 1:
        raise ManagerServiceError(f"The follower's account type has several symbols for {stem}: {', '.join(sorted(fit))}")
    return fit[0]


@dataclass
class AccountCreated:
    login: int
    master_password: str
    investor_password: str
    group: str
    leverage: int


@dataclass
class AccountState:
    balance: float
    equity: float
    credit: float
    margin: float
    margin_free: float
    profit: float = 0.0


@dataclass
class PositionInfo:
    ticket: int
    symbol: str
    side: str          # buy / sell
    volume_lots: float
    price_open: float
    price_current: float
    profit: float
    swap: float
    opened_at: int     # unix time
    login: int = 0

    @property
    def opened(self):
        from datetime import datetime, timezone
        return datetime.fromtimestamp(self.opened_at, tz=timezone.utc) if self.opened_at else None


@dataclass
class DealInfo:
    ticket: int
    time: int
    action: int        # 0 buy, 1 sell, 2 balance, 3 credit, 4 charge, 5 correction, 6 bonus, 7 commission
    entry: int         # 0 in, 1 out, 2 inout, 3 out by
    symbol: str
    volume_lots: float
    price: float
    profit: float
    swap: float
    commission: float
    comment: str
    position_id: int = 0
    gateway: str = ""      # LP / gateway name when the deal was hedged (A-book); empty for B-book
    external_id: str = ""  # LP ticket, also only present on hedged deals
    login: int = 0
    fee: float = 0.0
    market_bid: float = 0.0       # the market quote on the server at the moment of the deal (0 when MT5 did not give it)
    market_ask: float = 0.0
    price_gateway: float = 0.0    # the price the liquidity provider gave, for a hedged (A-book) deal
    digits: int = 0               # price digits of the symbol: the point is 10 ** -digits
    tick_size: float = 0.0        # the smallest price step, and what one step is worth for one lot in the account's currency
    tick_value: float = 0.0
    price_position: float = 0.0    # the price the position was opened at (on a deal that closes it)
    contract_size: float = 0.0     # units per lot, and the rate that turns the symbol's profit currency into the account's currency
    rate_profit: float = 0.0
    dealer: int = 0        # manager login that made a balance or credit entry

    @property
    def hedged(self) -> bool:
        return bool(self.gateway or self.external_id)

    @property
    def when(self):
        from datetime import datetime, timezone
        return datetime.fromtimestamp(self.time, tz=timezone.utc) if self.time else None


@dataclass
class DailyInfo:
    """One account at one day's close, from MT5's daily report."""
    login: int
    time: int          # report time, server clock
    balance: float
    credit: float
    floating: float
    equity: float
    group: str = ""


@dataclass
class UserInfo:
    """What the MT5 server holds for one login (no passwords)."""
    login: int
    name: str
    email: str
    group: str
    leverage: int
    country: str
    phone: str
    comment: str
    rights: int
    registration: int   # unix, server clock
    last_access: int    # unix, server clock
    balance: float
    equity: float
    credit: float

    @property
    def enabled(self) -> bool:
        return bool(self.rights & 1)

    @property
    def trade_disabled(self) -> bool:
        return bool(self.rights & 4)

    @property
    def registered(self):
        from datetime import datetime, timezone
        return datetime.fromtimestamp(self.registration, tz=timezone.utc) if self.registration else None

    @property
    def last_seen(self):
        from datetime import datetime, timezone
        # MT5 sets LastAccess = Registration until the first login
        if not self.last_access or self.last_access == self.registration:
            return None
        return datetime.fromtimestamp(self.last_access, tz=timezone.utc)


# MT5 deal actions used for money movements
DEAL_BALANCE = 2
DEAL_CREDIT = 3
DEAL_CHARGE = 4
DEAL_CORRECTION = 5
DEAL_BONUS = 6


def generate_password(length: int = 12) -> str:
    """MT5 requires at least 8 characters with three character classes. Make it obviously strong."""
    rng = secrets.SystemRandom()
    chars = [rng.choice(LETTERS_UP), rng.choice(LETTERS_LOW), rng.choice(DIGITS), rng.choice(SYMBOLS)]
    pool = LETTERS_UP + LETTERS_LOW + DIGITS + SYMBOLS
    chars += [rng.choice(pool) for _ in range(length - len(chars))]
    rng.shuffle(chars)
    return "".join(chars)


class ManagerService:
    """Interface. Use as a context manager so the connection is always closed."""

    backend = "abstract"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def create_account(self, *, name: str, email: str, group: str, leverage: int,
                       country: str = "", phone: str = "", comment: str = "", login: int = 0) -> AccountCreated:
        """Create an account. login=0: MT5 gives the number from its automatic range; otherwise MT5 is asked for this number."""
        raise NotImplementedError

    def set_password(self, login: int, investor: bool = False) -> str:
        raise NotImplementedError

    def account_state(self, login: int) -> AccountState:
        raise NotImplementedError

    def account_states(self, logins: list[int]) -> dict[int, AccountState]:
        """Account state for many logins in one server round trip where the backend supports it."""
        return {l: self.account_state(l) for l in logins}

    def balance_operation(self, login: int, amount: float, action: int, comment: str) -> int:
        """Deposit (positive) or withdraw (negative) money, credit or bonus. Returns the MT5 deal ticket."""
        raise NotImplementedError

    def user_info(self, login: int) -> "UserInfo | None":
        """The server's record for a login, or None if the server has no such account."""
        raise NotImplementedError

    def users_in_group(self, group: str) -> list["UserInfo"]:
        raise NotImplementedError

    def server_name(self) -> str:
        return ""

    def symbol_names(self, group: str) -> list[str]:
        """Every symbol the group can trade."""
        raise NotImplementedError

    def match_symbol(self, symbol: str, login: int) -> str:
        """The name this account trades the given instrument under."""
        raise NotImplementedError

    def contract_sizes(self) -> dict[str, float]:
        """{symbol: contract size}, to compare lots of cent and standard symbols."""
        raise NotImplementedError

    def server_time(self) -> int:
        """Now on the server's clock, the clock deal times are written in."""
        import time
        return int(time.time())

    def positions(self, login: int) -> list[PositionInfo]:
        raise NotImplementedError

    def positions_in_group(self, group: str) -> list[PositionInfo]:
        raise NotImplementedError

    def deals(self, login: int, from_ts: int, to_ts: int) -> list[DealInfo]:
        raise NotImplementedError

    def count_group_users(self, group: str) -> int:
        """Number of accounts in a group. Raises when the server cannot be asked, so 'unknown' never reads as 'empty'."""
        raise NotImplementedError

    def open_trade_counts(self, login: int) -> tuple[int, int]:
        """(open positions, pending orders). Raises when the server cannot be asked."""
        raise NotImplementedError

    def move_account(self, login: int, group: str) -> None:
        raise NotImplementedError

    def delete_account(self, login: int) -> None:
        """Delete a login on the server. Callers check first that it is a demo account."""
        raise NotImplementedError

    def set_trading(self, login: int, allowed: bool) -> None:
        """Allow or stop NEW trading for a login (the MT5 'trade disabled' right). Open positions stay open; nothing else on the account changes."""
        raise NotImplementedError

    def update_user(self, login: int, *, name: str, email: str, phone: str, country: str, leverage: int) -> None:
        """Change an account's details on the server."""
        raise NotImplementedError

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- fake backend

_FAKE_ACCOUNTS: dict[int, dict] = {}
_FAKE_SYMBOLS: dict = {}   # group -> {symbol: (contract size, currency)}, used by tests
_FAKE_CONTRACTS: dict = {}  # symbol -> contract size, used by tests
_FAKE_NEXT_LOGIN = [900001]


def _blank_fake(login: int) -> dict:
    return {"name": f"Test account {login}", "email": "", "group": "", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []}
_FAKE_NEXT_DEAL = [5000000]
_FAKE_DEALS_FAIL: list = []       # tests: a non-empty list makes the deal request fail
_FAKE_DAILY: list = []            # tests: DailyInfo rows the fake server returns as its daily reports
_FAKE_POSITIONS: dict[int, list] = {}  # tests may seed open positions here


class FakeManagerService(ManagerService):
    backend = "fake"

    def contract_sizes(self) -> dict[str, float]:
        return dict(_FAKE_CONTRACTS)

    def symbol_names(self, group: str) -> list[str]:
        return sorted(_FAKE_SYMBOLS.get(group) or ["EURUSD", "GBPUSD", "XAUUSD"])

    def group_symbols(self, group: str, stems: set | None = None) -> dict:
        return {name: _FAKE_SYMBOLS.get(group, {}).get(name, (100000.0, "USD")) for name in self.symbol_names(group)}

    def match_symbol(self, symbol: str, login: int) -> str:
        group = _FAKE_ACCOUNTS.get(login, {}).get("group", "")
        if group not in _FAKE_SYMBOLS:
            return symbol
        return pick_symbol(symbol, (100000.0, "USD"), _FAKE_SYMBOLS[group])

    def create_account(self, *, name, email, group, leverage, country="", phone="", comment="", login=0) -> AccountCreated:
        if login:
            if login in _FAKE_ACCOUNTS:
                raise ManagerServiceError(f"MT5 refused to create the account: login {login} already exists")
        else:
            login = _FAKE_NEXT_LOGIN[0]
            _FAKE_NEXT_LOGIN[0] += 1
        master, investor = generate_password(), generate_password()
        _FAKE_ACCOUNTS[login] = {"name": name, "email": email, "group": group, "leverage": leverage,
                                 "balance": 0.0, "credit": 0.0, "deals": []}
        return AccountCreated(login=login, master_password=master, investor_password=investor,
                              group=group, leverage=leverage)

    def set_password(self, login: int, investor: bool = False) -> str:
        if login not in _FAKE_ACCOUNTS and login < 900001:
            raise ManagerServiceError(f"Fake backend has no account {login}")
        return generate_password()

    def account_state(self, login: int) -> AccountState:
        acc = _FAKE_ACCOUNTS.setdefault(login, _blank_fake(login))
        floating = sum(p.profit for p in _FAKE_POSITIONS.get(login, []))
        equity = acc["balance"] + acc["credit"] + floating
        return AccountState(balance=acc["balance"], equity=equity, credit=acc["credit"], margin=0.0, margin_free=equity, profit=floating)

    def balance_operation(self, login: int, amount: float, action: int, comment: str) -> int:
        acc = _FAKE_ACCOUNTS.setdefault(login, _blank_fake(login))
        if action == DEAL_BALANCE and acc["balance"] + amount < 0:
            raise ManagerServiceError("Not enough money (fake backend)")
        if action in (DEAL_BALANCE, DEAL_BONUS, DEAL_CHARGE, DEAL_CORRECTION):
            acc["balance"] = round(acc["balance"] + amount, 2)
        elif action == DEAL_CREDIT:
            acc["credit"] = round(acc["credit"] + amount, 2)
        _FAKE_NEXT_DEAL[0] += 1
        import time
        acc["deals"].append(DealInfo(ticket=_FAKE_NEXT_DEAL[0], time=int(time.time()), action=action, entry=0, symbol="",
                                     volume_lots=0.0, price=0.0, profit=amount, swap=0.0, commission=0.0, comment=comment))
        return _FAKE_NEXT_DEAL[0]

    def user_info(self, login: int):
        acc = _FAKE_ACCOUNTS.get(login)
        if not acc:
            return None
        return UserInfo(login=login, name=acc["name"], email=acc["email"], group=acc["group"], leverage=acc["leverage"],
                        country="", phone="", comment="", rights=acc.get("rights", 355), registration=acc.get("registration", 0), last_access=0,
                        balance=acc["balance"], equity=acc["balance"] + acc["credit"], credit=acc["credit"])

    @staticmethod
    def _mask_match(mask: str, name: str) -> bool:
        return name.startswith(mask[:-1]) if mask.endswith("*") else name == mask

    def users_in_group(self, group: str):
        return [self.user_info(l) for l, a in _FAKE_ACCOUNTS.items() if self._mask_match(group, a["group"])]

    def count_group_users(self, group: str) -> int:
        return sum(1 for a in _FAKE_ACCOUNTS.values() if a.get("group") == group)

    def open_trade_counts(self, login: int) -> tuple[int, int]:
        return len(_FAKE_POSITIONS.get(login, [])), 0

    def move_account(self, login: int, group: str) -> None:
        _FAKE_ACCOUNTS[login]["group"] = group

    def set_trading(self, login: int, allowed: bool) -> None:
        if login not in _FAKE_ACCOUNTS:
            raise ManagerServiceError(f"Fake backend has no account {login}")
        rights = _FAKE_ACCOUNTS[login].get("rights", 355)
        _FAKE_ACCOUNTS[login]["rights"] = rights & ~4 if allowed else rights | 4

    def delete_account(self, login: int) -> None:
        if login not in _FAKE_ACCOUNTS:
            raise ManagerServiceError(f"Fake backend has no account {login}")
        if _FAKE_POSITIONS.get(login):
            raise ManagerServiceError("The account has open positions (fake backend)")
        del _FAKE_ACCOUNTS[login]

    def update_user(self, login: int, *, name, email, phone, country, leverage) -> None:
        _FAKE_ACCOUNTS[login].update(name=name, email=email, phone=phone, country=country, leverage=leverage)

    def server_name(self) -> str:
        return "Fake-Test-Server"

    def positions(self, login: int) -> list[PositionInfo]:
        return list(_FAKE_POSITIONS.get(login, []))

    def positions_in_group(self, group: str) -> list[PositionInfo]:
        """`group` may be an exact name or a mask ending in * (same as the live API)."""
        out = []
        for login, acc in _FAKE_ACCOUNTS.items():
            if self._mask_match(group, acc["group"]):
                out.extend(_FAKE_POSITIONS.get(login, []))
        return out

    def open_position(self, login: int, symbol: str, side: str, lots: float, comment: str = "") -> int:
        import time
        _FAKE_NEXT_DEAL[0] += 1
        ticket = _FAKE_NEXT_DEAL[0]
        acc = _FAKE_ACCOUNTS.setdefault(login, {"name": "", "email": "", "group": "", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []})
        _FAKE_POSITIONS.setdefault(login, []).append(PositionInfo(ticket=ticket, symbol=symbol, side=side, volume_lots=lots, price_open=1.0,
                                                                   price_current=1.0, profit=0.0, swap=0.0, opened_at=int(time.time()), login=login))
        acc["deals"].append(DealInfo(ticket=ticket, time=int(time.time()), action=0 if side == "buy" else 1, entry=0, symbol=symbol, volume_lots=lots,
                                     price=1.0, profit=0.0, swap=0.0, commission=0.0, comment=comment, position_id=ticket))
        return ticket

    def close_position(self, login: int, ticket: int, comment: str = "") -> bool:
        import time
        rows = _FAKE_POSITIONS.get(login, [])
        for p in rows:
            if p.ticket == ticket:
                rows.remove(p)
                acc = _FAKE_ACCOUNTS.setdefault(login, {"name": "", "email": "", "group": "", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []})
                acc["balance"] = round(acc["balance"] + p.profit, 2)
                _FAKE_NEXT_DEAL[0] += 1
                acc["deals"].append(DealInfo(ticket=_FAKE_NEXT_DEAL[0], time=int(time.time()), action=1 if p.side == "buy" else 0, entry=1, symbol=p.symbol,
                                             volume_lots=p.volume_lots, price=p.price_current, profit=p.profit, swap=p.swap, commission=0.0, comment=comment,
                                             position_id=ticket))
                return True
        return False

    def daily_reports(self, group: str, from_ts: int, to_ts: int) -> list["DailyInfo"]:
        return [d for d in _FAKE_DAILY if from_ts <= d.time <= to_ts and self._mask_match(group, d.group or "*")]

    def deals(self, login: int, from_ts: int, to_ts: int) -> list[DealInfo]:
        acc = _FAKE_ACCOUNTS.get(login, {"deals": []})
        return [d for d in acc.get("deals", []) if from_ts <= d.time <= to_ts]

    def deals_in_group(self, group: str, from_ts: int, to_ts: int, strict: bool = False) -> list[DealInfo]:
        if _FAKE_DEALS_FAIL:
            if strict:
                raise ManagerServiceError("Could not read the deals: test failure")
            return []
        out = []
        for login, acc in _FAKE_ACCOUNTS.items():
            if self._mask_match(group, acc["group"]):
                out.extend(replace(d, login=login) for d in acc.get("deals", []) if from_ts <= d.time <= to_ts)
        return out


# ---------------------------------------------------------------- live backend

class LiveManagerService(ManagerService):
    backend = "live"

    def __init__(self) -> None:
        from mt5_probe.config import load_config
        from mt5_probe.sdk import load_sdk

        sdk = load_sdk()
        if not sdk.available:
            raise ManagerServiceError(sdk.error or "MT5 Manager SDK not available")
        try:
            self.config = load_config()
        except ValueError as exc:
            raise ManagerServiceError(str(exc)) from exc
        self.sdk = sdk.module
        self.manager = self.sdk.ManagerAPI()
        ok = self.manager.Connect(self.config.server, self.config.login, self.config.password, 0, self.config.timeout_ms)
        if not ok:
            raise ManagerServiceError("Could not connect to the MT5 server: " + self._last_error())

    def _last_error(self) -> str:
        try:
            code, retcode, text = self.sdk.LastError()
            return f"{text or 'unknown error'} ({getattr(retcode, 'name', retcode)})"
        except Exception:
            return "unknown error"

    def close(self) -> None:
        try:
            self.manager.Disconnect()
        except Exception:
            pass

    def create_account(self, *, name, email, group, leverage, country="", phone="", comment="", login=0) -> AccountCreated:
        MTUser = self.sdk.MTUser
        user = MTUser(self.manager)
        if login:
            user.Login = int(login)          # a number from the CRM's live series; 0 lets MT5 choose from its automatic range
        user.Group = group
        user.Leverage = int(leverage)
        user.Name = name[:128]
        user.EMail = email[:64]
        if country:
            user.Country = country[:32]
        if phone:
            user.Phone = phone[:32]
        if comment:
            user.Comment = comment[:32]
        user.Rights = int(MTUser.EnUsersRights.USER_RIGHT_DEFAULT)
        master, investor = generate_password(), generate_password()
        result = self.manager.UserAdd(user, master, investor)
        if result is False or result is None:
            raise ManagerServiceError("MT5 refused to create the account: " + self._last_error())
        login = int(getattr(result, "Login", 0) or getattr(user, "Login", 0) or 0)
        if not login:
            raise ManagerServiceError("MT5 created the account but returned no login number.")
        return AccountCreated(login=login, master_password=master, investor_password=investor,
                              group=group, leverage=int(leverage))

    def set_password(self, login: int, investor: bool = False) -> str:
        MTUser = self.sdk.MTUser
        kind = MTUser.EnUsersPasswords.USER_PASS_INVESTOR if investor else MTUser.EnUsersPasswords.USER_PASS_MAIN
        new = generate_password()
        ok = self.manager.UserPasswordChange(kind, int(login), new)
        if not ok:
            raise ManagerServiceError("MT5 refused the password change: " + self._last_error())
        return new

    def account_state(self, login: int) -> AccountState:
        acc = self.manager.UserAccountRequest(int(login))
        if acc is False or acc is None:
            raise ManagerServiceError(f"MT5 returned no account data for {login}: " + self._last_error())
        g = lambda n: float(getattr(acc, n, 0.0) or 0.0)
        return AccountState(balance=g("Balance"), equity=g("Equity"), credit=g("Credit"), margin=g("Margin"),
                            margin_free=g("MarginFree"), profit=g("Profit"))

    def account_states(self, logins: list[int]) -> dict[int, AccountState]:
        out: dict[int, AccountState] = {}
        logins = [int(l) for l in logins]
        for i in range(0, len(logins), 200):
            chunk = logins[i:i + 200]
            rows = self.manager.UserAccountRequestByLogins(chunk)
            if rows is False or rows is None:
                continue
            for acc in rows:
                g = lambda n: float(getattr(acc, n, 0.0) or 0.0)
                out[int(acc.Login)] = AccountState(balance=g("Balance"), equity=g("Equity"), credit=g("Credit"), margin=g("Margin"),
                                                   margin_free=g("MarginFree"), profit=g("Profit"))
        return out

    def balance_operation(self, login: int, amount: float, action: int, comment: str) -> int:
        result = self.manager.DealerBalance(int(login), float(amount), int(action), comment[:32])
        if result is False or result is None:
            raise ManagerServiceError("MT5 refused the balance operation: " + self._last_error())
        # the SDK returns the deal ticket (int) or an object carrying it
        if isinstance(result, bool):
            return 0
        if isinstance(result, int):
            return int(result)
        return int(getattr(result, "Deal", 0) or 0)

    def _user_from(self, u, with_account: bool = True) -> UserInfo:
        g = lambda n, d=0: getattr(u, n, d)
        bal = eq = cr = 0.0
        if with_account:
            acc = self.manager.UserAccountRequest(int(u.Login))
            if acc not in (False, None):
                bal, eq, cr = float(acc.Balance or 0), float(acc.Equity or 0), float(acc.Credit or 0)
        else:
            bal = float(g("Balance", 0.0) or 0.0)
            cr = float(g("Credit", 0.0) or 0.0)
        return UserInfo(login=int(u.Login), name=str(g("Name", "")), email=str(g("EMail", "")), group=str(g("Group", "")),
                        leverage=int(g("Leverage", 0) or 0), country=str(g("Country", "")), phone=str(g("Phone", "")),
                        comment=str(g("Comment", "")), rights=int(g("Rights", 0) or 0), registration=int(g("Registration", 0) or 0),
                        last_access=int(g("LastAccess", 0) or 0), balance=bal, equity=eq, credit=cr)

    def user_info(self, login: int):
        u = self.manager.UserRequest(int(login))
        if u is False or u is None:
            return None
        return self._user_from(u)

    def users_in_group(self, group: str):
        rows = self.manager.UserRequestByGroup(group)
        if rows is False or rows is None:
            return []
        return [self._user_from(u, with_account=False) for u in rows]

    def _strict_rows(self, result, what: str) -> list:
        """A False answer means 'none' only when the server says Not found; anything else is an error."""
        if result is False or result is None:
            _, retcode, _text = self.sdk.LastError()
            if str(getattr(retcode, "name", retcode)) in ("MT_RET_ERR_NOTFOUND", "MT_RET_OK"):
                return []
            raise ManagerServiceError(f"Could not read {what}: " + self._last_error())
        return list(result)

    def count_group_users(self, group: str) -> int:
        return len(self._strict_rows(self.manager.UserRequestByGroup(group), "the accounts of this group"))

    def open_trade_counts(self, login: int) -> tuple[int, int]:
        positions = self._strict_rows(self.manager.PositionRequest(int(login)), "open positions")
        orders = self._strict_rows(self.manager.OrderRequestOpen(int(login)), "pending orders") if hasattr(self.manager, "OrderRequestOpen") else []
        return len(positions), len(orders)

    def update_user(self, login: int, *, name, email, phone, country, leverage) -> None:
        user = self.manager.UserRequest(int(login))
        if user is False or user is None:
            raise ManagerServiceError("Could not read the account: " + self._last_error())
        user.Name, user.EMail, user.Phone, user.Country, user.Leverage = name[:128], email[:64], phone[:32], country[:32], int(leverage)
        if not self.manager.UserUpdate(user):
            raise ManagerServiceError("The server refused the change: " + self._last_error())

    def set_trading(self, login: int, allowed: bool) -> None:
        user = self.manager.UserRequest(int(login))
        if user is False or user is None:
            raise ManagerServiceError("Could not read the account: " + self._last_error())
        rights = int(getattr(user, "Rights", 0) or 0)
        new = rights & ~4 if allowed else rights | 4          # bit 4 = trade disabled; every other right is kept as it is
        if new != rights:
            user.Rights = new
            if not self.manager.UserUpdate(user):
                raise ManagerServiceError("The server refused the change: " + self._last_error())

    def move_account(self, login: int, group: str) -> None:
        user = self.manager.UserRequest(int(login))
        if user is False or user is None:
            raise ManagerServiceError("Could not read the account: " + self._last_error())
        user.Group = group
        if not self.manager.UserUpdate(user):
            raise ManagerServiceError("The server refused the move: " + self._last_error())

    def delete_account(self, login: int) -> None:
        user = self.manager.UserRequest(int(login))
        if user is False or user is None:
            raise ManagerServiceError("Could not read the account: " + self._last_error())
        if not self.manager.UserDelete(int(login)):
            raise ManagerServiceError("The server refused to delete the account: " + self._last_error())

    def server_name(self) -> str:
        try:
            return str(self.manager.NetworkServer() or "")
        except Exception:
            return ""

    def positions(self, login: int) -> list[PositionInfo]:
        return self._positions_from(self.manager.PositionRequest(int(login)))

    def positions_in_group(self, group: str) -> list[PositionInfo]:
        return self._positions_from(self.manager.PositionRequestByGroup(group))

    def _dealer_request(self, login: int, symbol: str, side: str, lots: float, comment: str, position: int = 0) -> int:
        """Send a market request on behalf of a login through the dealer channel.

        Refused unless the owner has switched copying on, so nothing trades by accident. Closing a trade that was
        copied stays allowed after it is switched off.
        The result arrives through a sink; we wait up to 10 seconds for it."""
        import threading

        from trading.copier import open_copies, switched_on      # imported here: the copier itself uses this module
        if not (switched_on() or (position and open_copies())):
            raise ManagerServiceError("Trading from the CRM is off. Turn copying on on the Copy trading page.")
        M = self.sdk
        price = self._market_price(login, symbol, side)
        done = threading.Event()
        result: dict = {}

        class Sink:
            def OnDealerResult(self_inner, request):
                result["retcode"] = int(getattr(request, "ResultRetcode", -1) or -1)
                result["deal"] = int(getattr(request, "ResultDeal", 0) or 0)
                result["order"] = int(getattr(request, "ResultOrder", 0) or 0)
                result["comment"] = str(getattr(request, "ResultComment", ""))
                done.set()

            def OnDealerAnswer(self_inner, request):
                self_inner.OnDealerResult(request)

        req = M.MTRequest(self.manager)
        req.Action = TA_DEALER_POS_EXECUTE
        req.Login = int(login)
        req.Symbol = symbol
        req.Type = int(M.MTOrder.EnOrderType.OP_BUY) if side == "buy" else int(M.MTOrder.EnOrderType.OP_SELL)
        req.Volume = int(round(lots * 10000))
        req.TypeFill = int(M.MTOrder.EnOrderFilling.ORDER_FILL_IOC)
        req.PriceOrder = price
        req.Comment = comment[:31]
        if position:
            req.Position = int(position)
        ok = self.manager.DealerSend(req, Sink())
        if not ok:
            raise ManagerServiceError("DealerSend refused: " + self._last_error())
        if not done.wait(10):
            raise ManagerServiceError("No dealer answer within 10 seconds")
        if result.get("retcode") not in (0, 10009):  # TRADE_RETCODE_DONE
            raise ManagerServiceError(f"Trade rejected: retcode {result.get('retcode')} {result.get('comment')}")
        return result.get("order") or result.get("deal") or 0

    def server_time(self) -> int:
        return int(self.manager.TimeServer())

    def _load_symbols(self) -> None:
        """Prices and group symbol lists need symbols and groups loaded, which the ordinary connection does not do."""
        if getattr(self, "_symbols_on", False):
            return
        modes = self.sdk.ManagerAPI.EnPumpModes
        self.manager.Disconnect()
        if not self.manager.Connect(self.config.server, self.config.login, self.config.password,
                                    modes.PUMP_MODE_SYMBOLS | modes.PUMP_MODE_GROUPS, self.config.timeout_ms):
            raise ManagerServiceError("Could not connect to the MT5 server: " + self._last_error())
        self._symbols_on = True

    def symbol_names(self, group: str) -> list[str]:
        return sorted(self.group_symbols(group))

    def contract_sizes(self) -> dict[str, float]:
        self._load_symbols()
        out = {}
        for i in range(self.manager.SymbolTotal()):
            s = self.manager.SymbolNext(i)
            out[str(s.Symbol)] = lot_value(float(s.ContractSize), int(s.CalcMode), float(s.TickSize), float(s.TickValue))
        return out

    def group_symbols(self, group: str, stems: set | None = None) -> dict:
        """{name: (contract size, profit currency)} the group can trade, for the given instruments (all when None)."""
        self._load_symbols()
        out = {}
        for i in range(self.manager.SymbolTotal()):
            name = str(self.manager.SymbolNext(i).Symbol)
            if stems is None or symbol_stem(name) in stems:
                s = self.manager.SymbolGet(name, group)
                if s and int(s.TradeMode) != 0:     # 0 = trading disabled
                    out[name] = (float(s.ContractSize), str(s.CurrencyProfit))
        return out

    def match_symbol(self, symbol: str, login: int) -> str:
        self._load_symbols()
        user = self.manager.UserRequest(int(login))
        leader = self.manager.SymbolGet(symbol)
        if not user or not leader:
            raise ManagerServiceError(f"Could not read the account or {symbol}: " + self._last_error())
        return pick_symbol(symbol, (float(leader.ContractSize), str(leader.CurrencyProfit)),
                           self.group_symbols(user.Group, {symbol_stem(symbol), "EURUSD"}))

    def _market_price(self, login: int, symbol: str, side: str) -> float:
        """The current price of the account's group (with its markup). Refuses an old price, e.g. a closed market."""
        import time
        self._load_symbols()
        user = self.manager.UserRequest(int(login))
        if not user:
            raise ManagerServiceError("Could not read the account: " + self._last_error())
        self.manager.SelectedAdd(symbol)
        tick = None
        for _ in range(50):     # just after subscribing, the first answer can be an old or empty price: wait for a live one
            tick = self.manager.TickLast(symbol, user.Group)
            if tick and tick.bid > 0 and self.server_time() - int(tick.datetime) <= MAX_PRICE_AGE:
                break
            time.sleep(0.1)
        if not tick:
            raise ManagerServiceError(f"No price for {symbol} in group {user.Group}")
        if self.server_time() - int(tick.datetime) > MAX_PRICE_AGE:
            raise ManagerServiceError(f"The price of {symbol} is old (market closed?), so nothing was sent")
        price = float(tick.ask if side == "buy" else tick.bid)
        if price <= 0:
            raise ManagerServiceError(f"No price for {symbol}")
        return price

    def open_position(self, login: int, symbol: str, side: str, lots: float, comment: str = "") -> int:
        return self._dealer_request(login, symbol, side, lots, comment)

    def close_position(self, login: int, ticket: int, comment: str = "") -> bool:
        pos = next((p for p in self.positions(login) if p.ticket == ticket), None)
        if pos is None:
            return False
        self._dealer_request(login, pos.symbol, "sell" if pos.side == "buy" else "buy", pos.volume_lots, comment, position=ticket)
        return True

    def _positions_from(self, rows) -> list[PositionInfo]:
        if rows is False or rows is None:
            return []
        out = []
        for p in rows:
            vol = float(getattr(p, "VolumeExt", 0) or getattr(p, "Volume", 0) or 0)
            vol_lots = vol / 100000000.0 if getattr(p, "VolumeExt", None) else vol / 10000.0
            out.append(PositionInfo(
                ticket=int(getattr(p, "Position", 0)), symbol=str(getattr(p, "Symbol", "")), login=int(getattr(p, "Login", 0) or 0),
                side="buy" if int(getattr(p, "Action", 0)) == 0 else "sell", volume_lots=vol_lots,
                price_open=float(getattr(p, "PriceOpen", 0) or 0), price_current=float(getattr(p, "PriceCurrent", 0) or 0),
                profit=float(getattr(p, "Profit", 0) or 0), swap=float(getattr(p, "Storage", 0) or 0),
                opened_at=int(getattr(p, "TimeCreate", 0) or 0)))
        return out

    def deals(self, login: int, from_ts: int, to_ts: int) -> list[DealInfo]:
        return self._deals_from(self.manager.DealRequest(int(login), int(from_ts), int(to_ts)))

    def deals_in_group(self, group: str, from_ts: int, to_ts: int, strict: bool = False) -> list[DealInfo]:
        """strict: a refused request raises instead of reading as "no deals", for figures that would silently be wrong."""
        rows = self.manager.DealRequestByGroup(group, int(from_ts), int(to_ts))
        if strict:
            rows = self._strict_rows(rows, "the deals")
        return self._deals_from(rows)

    def daily_reports(self, group: str, from_ts: int, to_ts: int) -> list["DailyInfo"]:
        """MT5's own end-of-day reports (balance, credit, floating P/L and equity of each account at each day's close), read only."""
        rows = None
        for name in ("DailyRequestLightByGroup", "DailyRequestByGroup"):
            fn = getattr(self.manager, name, None)
            if fn is None:
                continue
            rows = fn(group, int(from_ts), int(to_ts))
            if rows not in (False, None):
                break
        rows = self._strict_rows(rows, "MT5's daily reports")
        g = lambda d, n: getattr(d, n, 0) or 0          # noqa: E731
        return [DailyInfo(login=int(g(d, "Login")), time=int(g(d, "Datetime")), balance=float(g(d, "Balance")), credit=float(g(d, "Credit")),
                          floating=float(g(d, "Profit")), equity=float(g(d, "ProfitEquity")), group=str(getattr(d, "Group", "") or ""))
                for d in rows]

    def _deals_from(self, rows) -> list[DealInfo]:
        if rows is False or rows is None:
            return []
        out = []
        for d in rows:
            vol = float(getattr(d, "VolumeExt", 0) or getattr(d, "Volume", 0) or 0)
            vol_lots = vol / 100000000.0 if getattr(d, "VolumeExt", None) else vol / 10000.0
            out.append(DealInfo(
                ticket=int(getattr(d, "Deal", 0)), time=int(getattr(d, "Time", 0) or 0),
                action=int(getattr(d, "Action", 0)), entry=int(getattr(d, "Entry", 0) or 0),
                symbol=str(getattr(d, "Symbol", "")), volume_lots=vol_lots, price=float(getattr(d, "Price", 0) or 0),
                profit=float(getattr(d, "Profit", 0) or 0), swap=float(getattr(d, "Storage", 0) or 0),
                commission=float(getattr(d, "Commission", 0) or 0), comment=str(getattr(d, "Comment", "")),
                position_id=int(getattr(d, "PositionID", 0) or 0),
                gateway=str(getattr(d, "Gateway", "") or "").strip(), external_id=str(getattr(d, "ExternalID", "") or "").strip(),
                login=int(getattr(d, "Login", 0) or 0), fee=float(getattr(d, "Fee", 0) or 0),
                market_bid=float(getattr(d, "MarketBid", 0) or 0), market_ask=float(getattr(d, "MarketAsk", 0) or 0),
                price_gateway=float(getattr(d, "PriceGateway", 0) or 0), digits=int(getattr(d, "Digits", 0) or 0),
                tick_size=float(getattr(d, "TickSize", 0) or 0), tick_value=float(getattr(d, "TickValue", 0) or 0),
                price_position=float(getattr(d, "PricePosition", 0) or 0),
                contract_size=float(getattr(d, "ContractSize", 0) or 0), rate_profit=float(getattr(d, "RateProfit", 0) or 0),
                dealer=int(getattr(d, "Dealer", 0) or 0)))
        return out


def using_fake_backend() -> bool:
    return str(getattr(settings, "CRM_MT5_FAKE", os.environ.get("CRM_MT5_FAKE", "0"))) == "1"


def get_manager_service() -> ManagerService:
    return FakeManagerService() if using_fake_backend() else LiveManagerService()
