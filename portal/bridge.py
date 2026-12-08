"""The Tools for Brokers bridge (Trade Processor API), read-only.

It knows for every MT5 deal how much was passed to which liquidity provider (A-book), how much was kept (B-book) and
what the broker earned on it. That matters because MT5 deals kept in-house through the bridge also carry an LP ticket
number, so the ticket alone cannot tell the books apart.

Settings in .env: TP_API_URL, TP_USERNAME, TP_PASSWORD, TP_PLATFORM_NAME. After the login only GET requests are made.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone as dt_tz

from django.conf import settings
from dotenv import dotenv_values

A_BOOK, B_BOOK = 2, 1          # the bridge's BookType
STEP = timedelta(days=7)
_lock = threading.Lock()
_token = {"value": "", "until": 0.0}


class BridgeError(RuntimeError):
    pass


def _setting(name: str) -> str:
    return (os.environ.get(name, "") or dotenv_values(settings.BASE_DIR / ".env").get(name) or "").strip()


def configured() -> bool:
    if sys.argv[1:2] == ["test"]:
        return False          # tests never reach the real bridge
    return all(_setting(n) for n in ("TP_API_URL", "TP_USERNAME", "TP_PASSWORD", "TP_PLATFORM_NAME"))


def _open(path: str, *, params=None, body=None, token: str = "") -> bytes:
    base = _setting("TP_API_URL").rstrip("/")
    if not base.startswith("https://"):
        raise BridgeError("The bridge address must start with https://")
    headers = {"Accept": "application/json", "User-Agent": "forex-crm"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise BridgeError(f"The bridge answered {exc.code}" + (": check its username and password." if exc.code in (400, 401, 403) else ".")) from None
    except (urllib.error.URLError, OSError):
        raise BridgeError("The bridge could not be reached.") from None


def _login() -> str:
    with _lock:
        if _token["value"] and time.time() < _token["until"]:
            return _token["value"]
        raw = _open("/api/Auth/Login", body={"Username": _setting("TP_USERNAME"), "Password": _setting("TP_PASSWORD")})
        try:
            _token["value"] = json.loads(raw)["JWT"]
        except (ValueError, KeyError, TypeError):
            raise BridgeError("The bridge did not give a login token.") from None
        _token["until"] = time.time() + 8 * 60        # its tokens live ten minutes
        return _token["value"]


def deals(start: datetime, end: datetime) -> list[dict]:
    """Every execution between two UTC times, one row per LP execution."""
    rows: dict[str, dict] = {}
    at = start
    while at <= end:
        upto = min(at + STEP, end)
        raw = _open("/api/Common/GetDeals", token=_login(), params={
            "platformName": _setting("TP_PLATFORM_NAME"), "from": f"{at:%Y-%m-%dT%H:%M:%S}", "to": f"{upto:%Y-%m-%dT%H:%M:%S}"})
        try:
            for row in json.loads(raw):
                rows[row["ID"]] = row
        except (ValueError, KeyError, TypeError):
            raise BridgeError("The bridge sent an answer that could not be read.") from None
        at = upto + timedelta(seconds=1)
    return list(rows.values())


def routes(start: datetime, end: datetime) -> dict[int, dict]:
    """{MT5 deal number: what happened to it} between two UTC times. Lots are the symbol's own lots."""
    out: dict[int, dict] = {}
    for row in deals(start, end):
        try:
            ticket = int(row["PlatformEntityID"])
            lots = float(row["Volume"]) / float(row["ContractSize"] or 1)
            profit = float(row["BrokerProfit"] or 0)
            book, lp = row["BookType"], str(row["LPName"] or "?")
        except (ValueError, KeyError, TypeError):
            continue
        r = out.setdefault(ticket, {"a": 0.0, "b": 0.0, "a_profit": 0.0, "b_profit": 0.0, "lps": defaultdict(float)})
        side = "a" if book == A_BOOK else "b"
        r[side] += lots
        r[side + "_profit"] += profit
        if side == "a":
            r["lps"][lp] += lots
    return out


def apply(mt5_deals: list, found: dict[int, dict]) -> list:
    """Make each deal's LP marks say what the bridge says: none for trades kept in-house, the LP's name for passed ones."""
    for d in mt5_deals:
        r = found.get(d.ticket)
        if r is None:
            d.external_id = ""        # not through the bridge: only a gateway name counts as passed
        elif r["a"] <= 0:
            d.gateway = d.external_id = ""
        else:
            d.gateway = max(r["lps"], key=r["lps"].get)
    return mt5_deals


def utc(server_epoch: float, offset: int) -> datetime:
    """A time on the MT5 server's clock as UTC, which is what the bridge uses."""
    return datetime.fromtimestamp(server_epoch - offset, dt_tz.utc)


def server_offset(server_now: int) -> int:
    return int(round((server_now - time.time()) / 3600.0)) * 3600


def load(server_now: int, oldest: int) -> tuple[dict | None, str]:
    """The bridge's account of every deal since a server time: (routes, "") or (None, why not)."""
    if not configured():
        return None, "The bridge is not set up."
    offset = server_offset(server_now)
    try:
        return routes(utc(oldest - 3600, offset), utc(server_now + 3600, offset)), ""
    except BridgeError as exc:
        return None, str(exc)


def share_passed(deal, found: dict | None) -> float:
    """How much of a deal went to a liquidity provider, 0 to 1."""
    r = found.get(deal.ticket) if found else None
    if r and r["a"] + r["b"] > 0:
        return r["a"] / (r["a"] + r["b"])
    return 1.0 if deal.hedged else 0.0


def lp_name_matches(bridge_name: str, account_name: str, alias: str = "") -> bool:
    """Is an LP account the one the bridge calls bridge_name? An alias from .env decides when given."""
    flat = lambda s: "".join(c for c in s.lower() if c.isalnum())
    if alias:
        return flat(alias) == flat(bridge_name)
    numbers = set(re.findall(r"\d{4,}", bridge_name)) & set(re.findall(r"\d{4,}", account_name))
    if numbers:        # "Internal Coverage 1003" is the MT5 coverage account 1003
        return True
    a, b = flat(bridge_name), flat(account_name)
    return len(a) >= 3 and (a in b or b in a)


def aliases() -> dict[str, str]:
    """{LP account name: what the bridge calls it}, from LPn_BRIDGE_NAME in .env."""
    out = {}
    for n in range(1, 10):
        name, alias = _setting(f"LP{n}_NAME"), _setting(f"LP{n}_BRIDGE_NAME")
        if name and alias:
            out[name] = alias
    return out
