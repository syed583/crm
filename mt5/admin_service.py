"""Changing MT5 group configuration through the Administrator API.

Needs the manager login to have administrator and group-configuration rights. Only the folders in
MANAGEABLE_PREFIXES are touched: they are the ones the CRM's manager login can also see, so it can check
that a group is empty before removing it.

Chosen like the manager service: CRM_MT5_FAKE=1 uses an in-memory stand-in.
"""

from __future__ import annotations

from dataclasses import dataclass

from .manager_service import ManagerServiceError, using_fake_backend

BS = chr(92)
MANAGEABLE_PREFIXES = ("real" + BS, "demo" + BS + "CRM" + BS)
CONNECT_FLAG = 2  # MT5 PERMISSION_ENABLE_CONNECTION


def manageable(name: str) -> bool:
    return any(name.startswith(p) for p in MANAGEABLE_PREFIXES)


@dataclass
class GroupConfig:
    name: str
    currency: str
    company: str
    connection: bool
    margin_call: float
    stop_out: float
    permissions_flags: int
    symbols: int = 0


class AdminService:
    backend = "base"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        pass

    def group(self, name: str) -> GroupConfig | None:
        raise NotImplementedError

    def names(self) -> list[str]:
        raise NotImplementedError

    def create_group(self, name: str, template: str) -> None:
        raise NotImplementedError

    def update_group(self, name: str, *, connection: bool, margin_call: float, stop_out: float) -> None:
        raise NotImplementedError

    def delete_group(self, name: str) -> None:
        raise NotImplementedError

    def set_spread_markup(self, name: str, points: int) -> None:
        raise NotImplementedError

    def spread_markups(self, name: str) -> list[int]:
        """The spread difference of each symbol setting in the group."""
        raise NotImplementedError

    def symbol_entries(self, name: str) -> list[tuple[str, int]]:
        """The group's symbol settings as (path, spread difference), for example ("Forex\\*", 10)."""
        raise NotImplementedError

    def symbol_paths(self) -> dict[str, str]:
        """{symbol: path on the server}, for example {"EURUSD": "Forex\\EURUSD"}."""
        raise NotImplementedError

    def set_entry_markups(self, name: str, points: dict[str, int]) -> None:
        """Set the spread difference of the group's symbol settings by path: {path: points}. Paths not given are left as they are."""
        raise NotImplementedError


# in-memory groups for development and tests; seeded from the CRM's imported groups on first use
_FAKE_GROUPS: dict[str, GroupConfig] = {}
_FAKE_SPREADS: dict[str, int] = {}
_FAKE_ENTRIES: dict[str, dict[str, int]] = {}          # group: {symbol setting path: spread difference}
FAKE_DEFAULT_ENTRIES = ("Forex\\*", "Metals\\*", "Indices\\*", "Energy\\*", "Crypto\\*", "Stocks\\*")
_FAKE_FOLDER = {"forex": "Forex", "gold": "Metals", "silver": "Metals", "indices": "Indices", "energy": "Energy", "crypto": "Crypto", "other": "Stocks"}


class FakeAdminService(AdminService):
    backend = "fake"

    def __init__(self) -> None:
        from .models import MT5Group
        for g in MT5Group.objects.filter(present_in_last_import=True):
            if g.name not in _FAKE_GROUPS:
                flags = g.permissions_flags if g.permissions_flags is not None else CONNECT_FLAG
                _FAKE_GROUPS[g.name] = GroupConfig(g.name, g.currency or "USD", g.company, bool(flags & CONNECT_FLAG),
                                                   g.margin_call or 100.0, g.margin_stop_out or 50.0, flags)

    def group(self, name):
        return _FAKE_GROUPS.get(name)

    def names(self):
        return list(_FAKE_GROUPS)

    def create_group(self, name, template):
        t = _FAKE_GROUPS[template]
        _FAKE_GROUPS[name] = GroupConfig(name, t.currency, t.company, t.connection, t.margin_call, t.stop_out, t.permissions_flags, t.symbols)
        _FAKE_ENTRIES[name] = dict(self._entries(template))

    def update_group(self, name, *, connection, margin_call, stop_out):
        g = _FAKE_GROUPS[name]
        g.connection, g.margin_call, g.stop_out = connection, margin_call, stop_out
        g.permissions_flags = (g.permissions_flags | CONNECT_FLAG) if connection else (g.permissions_flags & ~CONNECT_FLAG)

    def delete_group(self, name):
        _FAKE_GROUPS.pop(name, None)
        _FAKE_SPREADS.pop(name, None)
        _FAKE_ENTRIES.pop(name, None)

    def set_spread_markup(self, name, points):
        _FAKE_SPREADS[name] = int(points)
        if name in _FAKE_ENTRIES:                          # like MT5: the one markup goes on every symbol setting of the group
            _FAKE_ENTRIES[name] = {path: int(points) for path in _FAKE_ENTRIES[name]}

    def spread_markups(self, name):
        if name in _FAKE_ENTRIES:
            return list(_FAKE_ENTRIES[name].values())
        return [_FAKE_SPREADS.get(name, 0)]

    def _entries(self, name):
        if name not in _FAKE_ENTRIES:
            _FAKE_ENTRIES[name] = {path: _FAKE_SPREADS.get(name, 0) for path in FAKE_DEFAULT_ENTRIES}
        return _FAKE_ENTRIES[name]

    def symbol_entries(self, name):
        if name not in _FAKE_GROUPS:
            return []
        return list(self._entries(name).items())

    def symbol_paths(self):
        from .instruments import category
        from .manager_service import _FAKE_SYMBOLS
        names = {"EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "XAGUSD", "US30", "USOIL", "BTCUSD", "AAPL"}
        for symbols in _FAKE_SYMBOLS.values():
            names |= set(symbols)
        return {n: _FAKE_FOLDER.get(category(n), "Stocks") + "\\" + n for n in sorted(names)}

    def set_entry_markups(self, name, points):
        entries = self._entries(name)
        for path, value in points.items():
            if path in entries:
                entries[path] = int(value)


class LiveAdminService(AdminService):
    backend = "live"

    def __init__(self) -> None:
        from mt5_probe.config import load_config
        from mt5_probe.sdk import load_sdk

        sdk = load_sdk()
        if not sdk.available:
            raise ManagerServiceError(sdk.error or "MT5 Manager SDK not available")
        try:
            config = load_config()
        except ValueError as exc:
            raise ManagerServiceError(str(exc)) from exc
        self.sdk = sdk.module
        self.api = self.sdk.AdminAPI()
        if not self.api.Connect(config.server, config.login, config.password, 0, config.timeout_ms):
            raise ManagerServiceError("Could not connect as administrator: " + self._last_error())

    def _last_error(self) -> str:
        try:
            _, retcode, text = self.sdk.LastError()
            return f"{text or 'unknown error'} ({getattr(retcode, 'name', retcode)})"
        except Exception:
            return "unknown error"

    def close(self) -> None:
        try:
            self.api.Disconnect()
        except Exception:
            pass

    def _raw(self, name):
        for i in range(self.api.GroupTotal()):
            g = self.api.GroupNext(i)
            if g.Group == name:
                return g
        return None

    def names(self):
        return [self.api.GroupNext(i).Group for i in range(self.api.GroupTotal())]

    def group(self, name):
        g = self._raw(name)
        if g is None:
            return None
        flags = int(g.PermissionsFlags)
        return GroupConfig(g.Group, g.Currency, g.Company, bool(flags & CONNECT_FLAG), float(g.MarginCall), float(g.MarginStopOut),
                           flags, g.SymbolTotal())

    def create_group(self, name, template):
        g = self._raw(template)
        if g is None:
            raise ManagerServiceError(f"Template group {template} is not on the server.")
        g.Group = name
        if not self.api.GroupUpdate(g):
            raise ManagerServiceError("The server refused the new group: " + self._last_error())

    def update_group(self, name, *, connection, margin_call, stop_out):
        g = self._raw(name)
        if g is None:
            raise ManagerServiceError(f"Group {name} is not on the server.")
        flags = int(g.PermissionsFlags)
        flags = (flags | CONNECT_FLAG) if connection else (flags & ~CONNECT_FLAG)
        try:
            g.PermissionsFlags = self.sdk.MTConGroup.EnPermissionsFlags(flags)
        except (ValueError, TypeError):
            g.PermissionsFlags = flags
        g.MarginCall = float(margin_call)
        g.MarginStopOut = float(stop_out)
        if not self.api.GroupUpdate(g):
            raise ManagerServiceError("The server refused the change: " + self._last_error())

    def set_spread_markup(self, name, points):
        g = self._raw(name)
        if g is None:
            raise ManagerServiceError(f"Group {name} is not on the server.")
        if g.SymbolTotal() == 0:
            raise ManagerServiceError("The group has no symbol settings to add a spread to.")
        for i in range(g.SymbolTotal()):
            symbol = g.SymbolNext(i)
            symbol.SpreadDiff = int(points)
            if not g.SymbolUpdate(i, symbol):
                raise ManagerServiceError("Could not set the spread: " + self._last_error())
        if not self.api.GroupUpdate(g):
            raise ManagerServiceError("The server refused the spread: " + self._last_error())

    def spread_markups(self, name):
        g = self._raw(name)
        return [] if g is None else [int(g.SymbolNext(i).SpreadDiff) for i in range(g.SymbolTotal())]

    def symbol_entries(self, name):
        g = self._raw(name)
        if g is None:
            return []
        out = []
        for i in range(g.SymbolTotal()):
            entry = g.SymbolNext(i)
            out.append((str(getattr(entry, "Path", "") or ""), int(getattr(entry, "SpreadDiff", 0) or 0)))
        return out

    def symbol_paths(self):
        out = {}
        for i in range(self.api.SymbolTotal()):
            sym = self.api.SymbolNext(i)
            out[str(sym.Symbol)] = str(getattr(sym, "Path", "") or "")
        return out

    def set_entry_markups(self, name, points):
        g = self._raw(name)
        if g is None:
            raise ManagerServiceError(f"Group {name} is not on the server.")
        for i in range(g.SymbolTotal()):
            entry = g.SymbolNext(i)
            path = str(getattr(entry, "Path", "") or "")
            if path in points:
                entry.SpreadDiff = int(points[path])
                if not g.SymbolUpdate(i, entry):
                    raise ManagerServiceError("Could not set the spread: " + self._last_error())
        if not self.api.GroupUpdate(g):
            raise ManagerServiceError("The server refused the spread: " + self._last_error())

    def delete_group(self, name):
        if not self.api.GroupDelete(name):
            raise ManagerServiceError("The server refused to remove the group: " + self._last_error())


def get_admin_service() -> AdminService:
    return FakeAdminService() if using_fake_backend() else LiveAdminService()
