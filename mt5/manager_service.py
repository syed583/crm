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
from dataclasses import dataclass

from django.conf import settings

LETTERS_UP = string.ascii_uppercase
LETTERS_LOW = string.ascii_lowercase
DIGITS = string.digits
SYMBOLS = "!@#$%^&*-_=+"


class ManagerServiceError(RuntimeError):
    pass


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
                       country: str = "", phone: str = "", comment: str = "") -> AccountCreated:
        raise NotImplementedError

    def set_password(self, login: int, investor: bool = False) -> str:
        raise NotImplementedError

    def account_state(self, login: int) -> AccountState:
        raise NotImplementedError

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- fake backend

_FAKE_ACCOUNTS: dict[int, dict] = {}
_FAKE_NEXT_LOGIN = [900001]


class FakeManagerService(ManagerService):
    backend = "fake"

    def create_account(self, *, name, email, group, leverage, country="", phone="", comment="") -> AccountCreated:
        login = _FAKE_NEXT_LOGIN[0]
        _FAKE_NEXT_LOGIN[0] += 1
        master, investor = generate_password(), generate_password()
        _FAKE_ACCOUNTS[login] = {"name": name, "email": email, "group": group, "leverage": leverage,
                                 "balance": 0.0, "credit": 0.0}
        return AccountCreated(login=login, master_password=master, investor_password=investor,
                              group=group, leverage=leverage)

    def set_password(self, login: int, investor: bool = False) -> str:
        if login not in _FAKE_ACCOUNTS and login < 900001:
            raise ManagerServiceError(f"Fake backend has no account {login}")
        return generate_password()

    def account_state(self, login: int) -> AccountState:
        acc = _FAKE_ACCOUNTS.get(login, {"balance": 0.0, "credit": 0.0})
        return AccountState(balance=acc["balance"], equity=acc["balance"], credit=acc["credit"], margin=0.0,
                            margin_free=acc["balance"])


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

    def create_account(self, *, name, email, group, leverage, country="", phone="", comment="") -> AccountCreated:
        MTUser = self.sdk.MTUser
        user = MTUser(self.manager)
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
                            margin_free=g("MarginFree"))


def using_fake_backend() -> bool:
    return str(getattr(settings, "CRM_MT5_FAKE", os.environ.get("CRM_MT5_FAKE", "0"))) == "1"


def get_manager_service() -> ManagerService:
    return FakeManagerService() if using_fake_backend() else LiveManagerService()
