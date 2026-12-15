"""Reading data from the trade bridge (TFB Trade Processor) with its TP API. Reads only.

The calls are those of the "TP API reference" 4.14-10 (see docs/tp-api.md). The CRM signs in once with TP_USERNAME and TP_PASSWORD from .env
(POST /api/Auth/Login), keeps the token in memory for nine minutes (it is good for ten) and after that sends GET requests only, with one
exception: GetMarketDepthSnapshots is a POST in the TP API, but it only reads. So the CRM cannot place an order or change a setting on the bridge. The password and the token are never shown, logged, saved or put in an error message.
Nothing here writes to the database.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache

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


READ_ONLY_POSTS = ("/api/Common/GetMarketDepthSnapshots",)       # the only calls sent with POST: they read


def _get(path: str, _post: dict | None = None, **params):
    """GET one call and give back its JSON. A refused token is renewed once. Anything else wrong is a BridgeError in plain words."""
    query = "?" + urlencode({k: v for k, v in params.items() if v not in (None, "")}) if any(v not in (None, "") for v in params.values()) else ""
    data = None
    if _post is not None:
        if path not in READ_ONLY_POSTS:
            raise BridgeError("The CRM only sends reading calls to the bridge.")
        data = json.dumps(_post).encode()
    for attempt in (0, 1):
        status, body = _send(_address(path + query), data=data, token=_token(force=attempt == 1), max_bytes=MAX_REPLY)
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


def depth_snapshots(platform: str, order_ids: list, max_levels: int = 1) -> dict:
    """POST /api/Common/GetMarketDepthSnapshots (it only reads): the market depth Trade Processor saved when each order was placed. For an MT5
    platform an order id is the MT5 order number. Gives {"found": [...], "notFound": [...]}; empty unless "Save market depth" is on for the platform.
    Each found order has one entry per source: the platform (the prices sent to MT5, markup included) and each saved LP (its raw prices)."""
    reply = _get("/api/Common/GetMarketDepthSnapshots", _post={"platformName": platform, "orderId": [str(o) for o in order_ids], "maxLevels": max_levels})
    return reply if isinstance(reply, dict) else {"found": [], "notFound": []}


def best_prices(source: dict) -> tuple[float | None, float | None]:
    """(best bid, best ask) of one saved depth snapshot; None for a side that has no level."""
    def top(side):
        levels = [lv for lv in (source.get(side) or []) if isinstance(lv, dict) and _number(lv.get("price"))]
        return float(min(levels, key=lambda lv: lv.get("level", 0))["price"]) if levels else None
    return top("bids"), top("asks")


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


# ---- slippage: the price when the TP got the order against the price the deal was done at ---------------------------------------------------

MARKET_ORDERS = ("MarketOpen", "MarketClose")      # the ones with no price of the client's own to hold to; SL, TP, Stop, Limit and Stopout are left out
BOOKS = {2: "a", 1: "b"}                           # the TP's BookType: 2 = the order went to an A-book liquidity provider, 1 = B-book


def blank_slippage() -> dict:
    return {"deals": 0, "worse": 0, "better": 0, "same": 0, "money": 0.0, "left_out": 0}


def _deal_no(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def slippage(rows: list[dict], mt5_rows=(), detail: list | None = None) -> dict:
    """{"a": {...}, "b": {...}} from GetDeals rows. For each market order the gap is the price done at minus the price when the TP received
    the order (Buy), or the other way round (Sell), so a positive gap is a worse price for the client. money = gap x volume x the USD rate;
    positive = the client paid. Other kinds of order are only counted in left_out.
    mt5_rows (GetDealsData): when the same deal is there, the price the CLIENT got and the lots the CLIENT traded are MT5's own, not the TP's
    row (a TP row can be one slice of the client's deal, or a hedge of several). Several TP rows of one MT5 deal count once, with MT5's whole lots;
    a deal MT5 does not have is counted row by row, as the TP gives it. `detail`, if a list, gets one entry per counted deal (for the check command)."""
    mt5 = {_deal_no(m.get("Deal")): m for m in mt5_rows if _deal_no(m.get("Deal")) is not None}
    seen = set()
    out = {"a": blank_slippage(), "b": blank_slippage(), "logins": {}, "logins_book": {"a": {}, "b": {}}}      # logins_book: the same money, kept apart for each book
    for r in rows:
        side = out.get(BOOKS.get(int(_number(r.get("BookType")) or 0), ""))
        if side is None:
            continue
        key = _deal_no(r.get("PlatformEntityID"))
        twin = mt5.get(key)
        if twin is not None:
            if key in seen:
                continue
            seen.add(key)
        asked, got = _number(r.get("PlatformRequestPrice")), _number(r.get("PlatformExecutionPrice"))
        volume = _number(r.get("Volume")) or 0.0
        if twin is not None:
            got = _number(twin.get("Price")) or got
            lots, size = _number(twin.get("LotVolume")), _number(r.get("ContractSize"))
            if lots is not None and size:
                volume = lots * size
        if r.get("MtOrderType") not in MARKET_ORDERS or not asked or not got:
            side["left_out"] += 1
            continue
        gap = (got - asked) if str(r.get("Direction", "")).lower() == "buy" else (asked - got)
        side["deals"] += 1
        side["worse" if gap > 1e-12 else "better" if gap < -1e-12 else "same"] += 1
        money = gap * volume * (_number(r.get("UsdPriceConversionRate")) or 0.0)
        side["money"] += money
        if detail is not None:
            detail.append({"tp": r.get("ID"), "book": BOOKS.get(int(_number(r.get("BookType")) or 0), "").upper(), "symbol": r.get("Symbol"), "side": r.get("Direction"),
                           "type": r.get("MtOrderType"), "request": asked, "executed": got, "gap": round(gap, 8), "volume": round(volume, 6),
                           "rate": r.get("UsdPriceConversionRate"), "money": round(money, 2), "from_mt5": twin is not None})
        login = str(r.get("Login", "")).strip()
        if login:
            out["logins"][login] = out["logins"].get(login, 0.0) + money
            mine = out["logins_book"][BOOKS[int(_number(r.get("BookType")) or 0)]]
            mine[login] = mine.get(login, 0.0) + money
    for side in (out["a"], out["b"]):
        side["money"] = round(side["money"], 2) + 0.0
    out["logins"] = {k: round(v, 2) + 0.0 for k, v in out["logins"].items()}
    out["logins_book"] = {b: {k: round(v, 2) + 0.0 for k, v in per.items()} for b, per in out["logins_book"].items()}
    return out


def _slip_key(platform: str, day) -> str:
    return "tp.slippage3." + "".join(c if c.isalnum() else "_" for c in platform) + "." + day.isoformat()


def day_slippage(platform: str, day) -> dict:
    """slippage() of one day (the bridge's own clock, which matches MT5's), kept: a day that is over for good, a day that is still going for five minutes."""
    today = datetime.utcnow().date()
    key = _slip_key(platform, day)
    found = cache.get(key)
    if found is None:
        start = datetime(day.year, day.month, day.day)
        found = slippage(deals(platform, start, start + DAY), mt5_deals(platform, start, start + DAY))
        cache.set(key, found, 300 if day >= today else 12 * 3600)
    return found


def period_slippage(platform: str, first, last, budget_seconds: float = 8.0) -> dict:
    """The sums of day_slippage() from `first` to `last` (dates). Days not kept yet are asked from the bridge one at a time until the time budget is
    used up; `left` is how many days are still to come, so the page asks again until it is 0 and the bridge is never asked twice for a day."""
    out = {"a": blank_slippage(), "b": blank_slippage(), "logins": {}, "logins_book": {"a": {}, "b": {}}, "left": 0, "days": 0}
    started, day = time.monotonic(), first
    while day <= last:
        if cache.get(_slip_key(platform, day)) is None and time.monotonic() - started >= budget_seconds:
            out["left"] += 1
        else:
            part = day_slippage(platform, day)
            out["days"] += 1
            for book in ("a", "b"):
                for k, v in part[book].items():
                    out[book][k] += v
            for login, money in part.get("logins", {}).items():
                out["logins"][login] = out["logins"].get(login, 0.0) + money
            for book in ("a", "b"):
                for login, money in part.get("logins_book", {}).get(book, {}).items():
                    out["logins_book"][book][login] = out["logins_book"][book].get(login, 0.0) + money
        day += DAY
    for book in ("a", "b"):
        out[book]["money"] = round(out[book]["money"], 2) + 0.0
    out["logins"] = {k: round(v, 2) + 0.0 for k, v in out["logins"].items()}
    out["logins_book"] = {b: {k: round(v, 2) + 0.0 for k, v in per.items()} for b, per in out["logins_book"].items()}
    return out
