"""Reading data from the trade bridge (TFB Trade Processor) with its TP API. Reads only.

The calls are those of the "TP API reference" 4.14-10 (see docs/tp-api.md). The CRM signs in once with TP_USERNAME and TP_PASSWORD from .env
(POST /api/Auth/Login), keeps the token in memory for nine minutes (it is good for ten) and after that sends GET requests only, so it cannot
place an order or change a setting on the bridge. The password and the token are never shown, logged, saved or put in an error message.
Nothing here writes to the database.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.conf import settings

from portal.bridge import BridgeError, _address, _find_token, _json, _send

TOKEN_SECONDS = 9 * 60            # the bridge says ten minutes
MAX_REPLY = 40_000_000
DAY = timedelta(days=1)
_signed_in = {"key": None, "token": "", "until": 0.0}


def forget_token() -> None:
    _signed_in.update(key=None, token="", until=0.0)


def _token(force: bool = False) -> str:
    missing = [n for n in ("TP_API_URL", "TP_USERNAME", "TP_PASSWORD") if not getattr(settings, n, "")]
    if missing:
        raise BridgeError(f"Put {', '.join(missing)} in .env first.")
    key = (settings.TP_API_URL, settings.TP_USERNAME)
    if not force and _signed_in["key"] == key and time.monotonic() < _signed_in["until"]:
        return _signed_in["token"]
    data = json.dumps({"username": settings.TP_USERNAME, "password": settings.TP_PASSWORD}).encode()
    status, body = _send(_address("/api/Auth/Login"), data=data)
    if status in (400, 401, 403):
        raise BridgeError(f"The bridge refused the sign-in (HTTP {status}). Check TP_USERNAME and TP_PASSWORD in .env.")
    if status != 200:
        raise BridgeError(f"The bridge answered the sign-in with HTTP {status}.")
    reply = _json(body)
    token = _find_token(reply if reply is not None else body.decode("utf-8", "replace").strip())
    if not token:
        raise BridgeError("The bridge answered the sign-in, but gave no token the CRM recognises.")
    _signed_in.update(key=key, token=token, until=time.monotonic() + TOKEN_SECONDS)
    return token


def _get(path: str, **params):
    """GET one call and give back its JSON. A refused token is renewed once. Anything else wrong is a BridgeError in plain words."""
    query = "?" + urlencode({k: v for k, v in params.items() if v not in (None, "")}) if any(v not in (None, "") for v in params.values()) else ""
    for attempt in (0, 1):
        status, body = _send(_address(path + query), token=_token(force=attempt == 1), max_bytes=MAX_REPLY)
        if status != 401 or attempt == 1:
            break
    if status == 401:
        raise BridgeError("The bridge refused the token it had just given. The CRM sends it as 'Authorization: Bearer <token>'; ask the bridge provider if this user may read.")
    if status == 403:
        raise BridgeError(f"This bridge user is not allowed to read {path.split('/api/')[-1]}.")
    if status != 200:
        raise BridgeError(f"The bridge answered {path.split('/api/')[-1]} with HTTP {status}.")
    reply = _json(body)
    if reply is None:
        raise BridgeError(f"The bridge's answer to {path.split('/api/')[-1]} could not be read.")
    return reply


def _rows(reply) -> list[dict]:
    if isinstance(reply, dict):
        lists = [v for v in reply.values() if isinstance(v, list)]
        reply = lists[0] if len(lists) == 1 else []
    return [r for r in reply if isinstance(r, dict)] if isinstance(reply, list) else []


def version():
    """The TP API version. This is the one call that needs no sign-in."""
    status, body = _send(_address("/api/Auth/Version"))
    if status != 200:
        raise BridgeError(f"The bridge answered the version call with HTTP {status}.")
    return body.decode("utf-8", "replace").strip().strip('"')


def platforms() -> list[dict]:
    """GET /api/Common/GetPlatforms: [{"Name", "Type", "IP"}]. Type 0 is MT5."""
    return _rows(_get("/api/Common/GetPlatforms"))


def deals(platform: str, start: datetime, end: datetime, deal_type: str = "TRADE") -> list[dict]:
    """GET /api/Common/GetDeals: one row for each LP execution of a deal, with the prices Trade Processor saw. start and end are UTC."""
    return _rows(_get("/api/Common/GetDeals", PlatformName=platform, From=start.strftime("%Y-%m-%dT%H:%M:%S"),
                      To=end.strftime("%Y-%m-%dT%H:%M:%S"), DealType=deal_type))


def mt5_deals(platform: str, start: datetime, end: datetime) -> list[dict]:
    """GET /api/Mt5/GetDealsData: the LP deals of an MT5 platform, with MT5's own deal number, profit, commission and the LP request price."""
    return _rows(_get("/api/Mt5/GetDealsData", PlatformName=platform, From=start.strftime("%Y-%m-%d %H:%M:%S"), To=end.strftime("%Y-%m-%d %H:%M:%S")))


def mt5_users(platform: str) -> list[dict]:
    """GET /api/Mt5/GetUsers: login, group, country, leverage and currency."""
    return _rows(_get("/api/Mt5/GetUsers", platformName=platform))


def non_trading_orders(start: datetime, end: datetime) -> list[dict]:
    """GET /api/Common/GetNonTradingOrders: the orders Trade Processor sent to LPs itself (continuous execution, switches, B-book hedging)."""
    return _rows(_get("/api/Common/GetNonTradingOrders", From=start.strftime("%Y-%m-%dT%H:%M:%S"), To=end.strftime("%Y-%m-%dT%H:%M:%S")))


def in_days(fetch, start: datetime, end: datetime):
    """Ask for one day at a time, so no single answer is too big for the bridge or for us."""
    out, at = [], start
    while at < end:
        stop = min(at + DAY, end)
        out += fetch(at, stop)
        at = stop
    return out


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def summary(rows: list[dict]) -> dict:
    """Plain figures from GetDeals rows. No login, name or price of any one deal is kept in it."""
    out = {"deals": len(rows), "book": {}, "order_type": {}, "lp": {}, "broker_profit": 0.0, "trader_profit": 0.0, "markup_points": 0.0,
           "with_both_prices": 0, "worse_for_client": 0, "better_for_client": 0, "same_price": 0, "avg_lp_ms": None}
    ms = []
    for r in rows:
        for key, field in (("book", "BookType"), ("order_type", "MtOrderType"), ("lp", "LPName")):
            name = str(r.get(field, "unknown"))
            out[key][name] = out[key].get(name, 0) + 1
        out["broker_profit"] += _number(r.get("BrokerProfit")) or 0.0
        out["trader_profit"] += _number(r.get("TraderProfit")) or 0.0
        out["markup_points"] += _number(r.get("ExecutionMarkup")) or 0.0
        if _number(r.get("LPExecutionPeriod")) is not None:
            ms.append(_number(r["LPExecutionPeriod"]))
        asked, got = _number(r.get("PlatformRequestPrice")), _number(r.get("PlatformExecutionPrice"))
        if asked and got:
            out["with_both_prices"] += 1
            worse = (got - asked) if str(r.get("Direction", "")).lower() == "buy" else (asked - got)       # positive = a worse price for the client
            out["worse_for_client" if worse > 1e-12 else "better_for_client" if worse < -1e-12 else "same_price"] += 1
    out["avg_lp_ms"] = round(sum(ms) / len(ms), 1) if ms else None
    for key in ("broker_profit", "trader_profit", "markup_points"):
        out[key] = round(out[key], 2)
    return out
