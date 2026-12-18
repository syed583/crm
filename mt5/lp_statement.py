"""The LP statement: what we owe each liquidity provider (LP) and what it owes us, from the deals the coverage accounts really have.

Read only on MT5. The deal history of every coverage account (the COVERAGE_n_* entries of .env, mt5/coverage.py) for a range of server days is fetched
ONCE and stored in the database under a snapshot (LPSnapshot / LPDeal). The statement page and the commands read only the stored deals, so the same dates
give the same figures until somebody takes a new snapshot; live and old data are never added in one total.

The web service cannot start MT5, so the page only ASKS (a snapshot with status "requested"); the collector (the scheduled task `lp_eod --collect`) fetches it.

Signs, as MT5 books them on OUR account at the LP: a plus is money the LP owes us, a minus is money we owe the LP. Commission, swap and fees are normally minus.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone as dj_timezone

from mt5 import coverage
from mt5.models import LPDeal, LPSnapshot

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
TRADES = (0, 1)
MAX_DAYS = 400


def D(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(CENT)


def day_of(server_seconds: int) -> date:
    """MT5 gives deal times as server-clock seconds: read them as plain clock time, the way the server's own days are cut."""
    return datetime.fromtimestamp(server_seconds, tz=timezone.utc).date()


# ------------------------------------------------------------------------------------------------ fetching

def request(start: date, end: date) -> LPSnapshot:
    """The web page asks for a fresh snapshot. If one is already waiting for these dates, that one is used (pressing twice asks once)."""
    waiting = LPSnapshot.objects.filter(start=start, end=end, status=LPSnapshot.REQUESTED).first()
    return waiting or LPSnapshot.objects.create(start=start, end=end, status=LPSnapshot.REQUESTED)


def waiting(start: date, end: date) -> LPSnapshot | None:
    return LPSnapshot.objects.filter(start=start, end=end, status=LPSnapshot.REQUESTED).first()


def latest(start: date, end: date) -> LPSnapshot | None:
    return LPSnapshot.objects.filter(start=start, end=end, status=LPSnapshot.DONE).order_by("-taken_at", "-id").first()


def _read_client_deals(start: date, end: date):
    """The clients' own deals of these days from the MT5 manager API (only to see which client each LP deal was hedged for). (deals, note)."""
    try:
        from mt5.manager_service import ManagerServiceError, get_manager_service
        from portal.tradecosts import _ts
        with get_manager_service() as svc:
            return list(svc.deals_in_group("*", _ts(start, time.min), _ts(end, time.max), strict=True)), ""
    except Exception as exc:               # includes ManagerServiceError: the statement still works, only the client column and the markup are missing
        return None, f"The clients' deals could not be read ({type(exc).__name__}: {exc})."


def _read_tp_rows(start: date, end: date):
    """The Trade Processor's own record of each LP execution of these days (GetDeals, read only): it links an LP deal to the client's MT5 deal
    (PlatformEntityID). (rows, note); the statement still works without it, only the markup is then "not available"."""
    try:
        from portal import tp_api
        first = datetime.combine(start - timedelta(days=1), time.min)
        last = datetime.combine(end + timedelta(days=2), time.min)
        rows = []
        for p in tp_api.platforms():
            if p.get("Type") == 0 and p.get("Name"):
                rows += tp_api.deals(p["Name"], first, last)
        return rows, ""
    except Exception as exc:
        return None, f"The Trade Processor's deal list could not be read ({type(exc).__name__}: {exc})."


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _tp_index(tp_rows) -> dict:
    """Every text value of a Trade Processor row that could be a reference (8+ characters, no spaces, not a date), braces cut off, pointing at its row.
    The field names are not needed: an LP's own reference is simply found wherever the TP wrote it."""
    index: dict[str, dict] = {}
    for row in tp_rows or ():
        for value in row.values():
            if isinstance(value, str):
                v = value.strip().strip("{}")
                if len(v) >= 8 and " " not in v and not _DATE.match(v):
                    index.setdefault(v, row)
    return index


def match_clients(lp_deals: list[dict], client_deals, tp_rows=None) -> dict:
    """Mark each LP trade deal with the client deal it was hedged for: the client deal's ExternalID is the LP's reference, which MT5 shows on the LP side as the
    deal ticket, the external id or the comment. One client deal's commission and swap is given to the FIRST LP deal that matches it, so a client order that
    reached the LP in several legs is not counted twice. Returns {"matched", "trades", "note"}."""
    by_ref: dict[str, list] = {}
    for c in client_deals or ():
        ref = str(getattr(c, "external_id", "") or "").strip()
        if ref and getattr(c, "action", 0) in TRADES:
            by_ref.setdefault(ref, []).append(c)
    by_ticket = {int(c.ticket): c for c in client_deals or () if getattr(c, "action", 0) in TRADES}
    tp_index = _tp_index(tp_rows)
    used: set[int] = set()
    matched = trades = 0
    for d in lp_deals:
        if d["type"] not in TRADES:
            continue
        trades += 1
        d["client_login"] = d["client_commission"] = d["client_swap"] = None
        keys = [(str(d["ticket"]), "ref"), (d.get("external_id", ""), "ref"), (d.get("comment", ""), "ref"), (d.get("external_id", ""), "tp"), (d.get("comment", ""), "tp")]
        for key, how in keys:
            key = (key or "").strip().strip("{}")
            if not key:
                continue
            if how == "ref":
                hits = by_ref.get(key)
            else:                                                  # through the Trade Processor: its row for this LP execution names the client's MT5 deal
                row = tp_index.get(key)
                try:
                    entity = int(float(row.get("PlatformEntityID"))) if row else None
                except (TypeError, ValueError):
                    entity = None
                hits = [by_ticket[entity]] if entity in by_ticket else None
            if not hits:
                continue
            c = hits[0]
            d["client_login"] = int(c.login)
            first = c.ticket not in used
            used.add(c.ticket)
            d["client_commission"] = round(float(c.commission), 2) if first else 0.0
            d["client_swap"] = round(float(c.swap), 2) if first else 0.0
            matched += 1
            break
    return {"matched": matched, "trades": trades}


def take(start: date, end: date, api=None, environ=None, client_reader=None, now: datetime | None = None, snapshot: LPSnapshot | None = None, tp_reader=None) -> LPSnapshot:
    """Fetch the deals of every coverage account now and store them under one snapshot. An account that cannot be read is kept as NOT READ with its error (never as
    zero). Read only on MT5."""
    accounts, problems = coverage.configured(environ)
    path = coverage.terminal_path(environ)
    results = [coverage.fetch_deals(a, start, end, api=api, path=path) for a in accounts]
    reader = client_reader or _read_client_deals
    client_deals, note = reader(start, end)
    tp_rows, tp_note = (tp_reader or _read_tp_rows)(start, end) if client_deals is not None else (None, "")
    info = {"read": client_deals is not None, "note": (note + " " + tp_note).strip(), "client_deals": len(client_deals or ()), "tp_rows": len(tp_rows or ()), "matched": 0, "trades": 0}
    with transaction.atomic():
        snap = snapshot or LPSnapshot(start=start, end=end)
        snap.status, snap.taken_at = LPSnapshot.DONE, now or dj_timezone.now()
        snap.save()
        snap.deals.all().delete()
        entries = []
        for r in results:
            deals = r.get("deals") or []
            if r["ok"] and client_deals is not None:
                m = match_clients(deals, client_deals, tp_rows)
                info["matched"] += m["matched"]
                info["trades"] += m["trades"]
            elif r["ok"]:
                info["trades"] += sum(1 for d in deals if d["type"] in TRADES)
            LPDeal.objects.bulk_create([
                LPDeal(snapshot=snap, coverage_n=r["n"], coverage_name=r["name"], coverage_login=r["login"], ticket=d["ticket"], position_id=d["position_id"],
                       deal_time=d["time"], day=day_of(d["time"]), deal_type=d["type"], symbol=d["symbol"], volume=d["volume"], price=d["price"], profit=D(d["profit"]),
                       swap=D(d["swap"]), commission=D(d["commission"]), fee=D(d["fee"]), comment=d["comment"], external_id=d["external_id"],
                       client_login=d.get("client_login"), client_commission=None if d.get("client_commission") is None else D(d["client_commission"]),
                       client_swap=None if d.get("client_swap") is None else D(d["client_swap"]))
                for d in deals])
            entries.append({"n": r["n"], "name": r["name"], "login": r["login"], "server": r["server"], "ok": bool(r["ok"]), "error": r["error"],
                            "currency": r.get("currency", ""), "deals": len(deals), "utc_offset": r.get("server_utc_offset"), "balances": r.get("balances")})
        snap.accounts = entries + [{"n": 0, "name": "", "login": 0, "server": "", "ok": False, "error": p, "currency": "", "deals": 0, "problem": True} for p in problems]
        snap.client_match = info
        snap.save()
    return snap


def process_requests(api=None, environ=None, client_reader=None, now: datetime | None = None, tp_reader=None) -> str:
    """For the collector: fetch every snapshot the web page asked for."""
    asked = list(LPSnapshot.objects.filter(status=LPSnapshot.REQUESTED).order_by("id"))
    for snap in asked:
        take(snap.start, snap.end, api=api, environ=environ, client_reader=client_reader, now=now, snapshot=snap, tp_reader=tp_reader)
    return f"LP statement: {len(asked)} snapshot(s) taken"


# ------------------------------------------------------------------------------------------------ the statement

def _short(start: date, end: date) -> str:
    return f"{start:%d %b %Y}" if start == end else f"{start:%d %b} to {end:%d %b %Y}"


def owe(amount: Decimal | None, what: str) -> str:
    """The plain-words reading of a signed amount at the LP."""
    if amount is None:
        return f"not available: {what}"
    if amount < 0:
        return f"We owe LP {what}: {abs(amount):,.2f}"
    if amount > 0:
        return f"LP owes us {what}: {amount:,.2f}"
    return f"Nothing owed for {what}: 0.00"


def _blank() -> dict:
    return {"deals": 0, "lots": 0.0, "profit": ZERO, "commission": ZERO, "swap": ZERO, "fee": ZERO, "net": ZERO}


def _add(row: dict, d) -> None:
    row["deals"] += 1
    row["lots"] = round(row["lots"] + d["volume"], 2)
    for key in ("profit", "commission", "swap", "fee"):
        row[key] += d[key]
    row["net"] += d["profit"] + d["commission"] + d["swap"] + d["fee"]


def statement(snap: LPSnapshot) -> dict:
    """The figures of one stored snapshot. Only stored deals are used. Accounts in a currency other than USD are listed but not added to a total.
    Every LP total is worked out twice, once by adding its rows and once straight from the stored deals, and the difference is shown (it must be 0.00)."""
    deals = list(snap.deals.filter(deal_type__in=TRADES).values("coverage_n", "client_login", "volume", "profit", "commission", "swap", "fee", "client_commission", "client_swap"))
    other = dict(snap.deals.exclude(deal_type__in=TRADES).values_list("coverage_n").annotate(n=Count("id")))
    direct = {r["coverage_n"]: r for r in snap.deals.filter(deal_type__in=TRADES).values("coverage_n").annotate(
        profit=Sum("profit"), commission=Sum("commission"), swap=Sum("swap"), fee=Sum("fee"), deals=Count("id"))}
    lps, usd = [], []
    for a in snap.accounts:
        if a.get("problem"):
            continue
        lp = {"n": a["n"], "name": a["name"], "login": a["login"], "ok": a["ok"], "error": a["error"], "currency": a["currency"], "other_deals": other.get(a["n"], 0),
              "counted": a["ok"] and a["currency"] == "USD", "rows": [], "total": _blank(), "lines": [], "check": None, "markup": None, "balances": None}
        lps.append(lp)
        if not a["ok"]:
            continue
        rows: dict = {}
        for d in (x for x in deals if x["coverage_n"] == a["n"]):
            _add(rows.setdefault(d["client_login"], {"client_login": d["client_login"], **_blank(), "client_commission": ZERO, "client_swap": ZERO}), d)
            row = rows[d["client_login"]]
            row["client_commission"] += d["client_commission"] or ZERO
            row["client_swap"] += d["client_swap"] or ZERO
            _add(lp["total"], d)
        lp["rows"] = sorted(rows.values(), key=lambda r: (r["client_login"] is None, r["client_login"] or 0))
        t = lp["total"]
        for r in lp["rows"]:
            r["markup"] = None if r["client_login"] is None else {"commission": r["commission"] - r["client_commission"], "swap": r["swap"] - r["client_swap"]}
        raw = a.get("balances")
        if raw:                                       # the balance at the start of the first day and at the end of the last, worked out from the balance now and the same deals
            bal = {k: Decimal(raw[k]) for k in ("opening", "closing", "deposits", "withdrawals", "other", "excluded", "balance_now")}
            bal["net"] = t["net"]
            bal["gap"] = bal["opening"] + bal["deposits"] - bal["withdrawals"] + bal["other"] + t["net"] - bal["closing"]
            bal["opening_set"] = raw.get("opening_set")
            lp["balances"] = bal
        # the check: the rows added up against the same figures straight from the stored deals
        x = direct.get(a["n"]) or {"profit": ZERO, "commission": ZERO, "swap": ZERO, "fee": ZERO, "deals": 0}
        by_rows = sum((r["net"] for r in lp["rows"]), ZERO)
        straight = (x["profit"] or ZERO) + (x["commission"] or ZERO) + (x["swap"] or ZERO) + (x["fee"] or ZERO)
        lp["check"] = {"rows": by_rows, "deals": straight, "difference": by_rows - straight, "total_difference": t["net"] - straight}
        matched = all(r["client_login"] is not None for r in lp["rows"]) and bool(lp["rows"])
        if matched:
            lp["markup"] = {"commission": sum((r["markup"]["commission"] for r in lp["rows"]), ZERO), "swap": sum((r["markup"]["swap"] for r in lp["rows"]), ZERO)}
        window = _short(snap.start, snap.end)
        who = f"coverage account {a['name']} ({a['login']})"
        lp["lines"] = [
            {"label": "Client trading result", "amount": t["profit"], "words": owe(t["profit"], "trading result"),
             "why": f"sum of profit of the {t['deals']} trade deals in the deal history, {who}, {window}. The clients' hedged trades, as they ended on our account at the LP."},
            {"label": "Commission", "amount": t["commission"], "words": owe(t["commission"], "commission"),
             "why": f"sum of commission from the deal history, {who}, {window}."},
            {"label": "Swap", "amount": t["swap"], "words": owe(t["swap"], "swap"),
             "why": f"sum of swap from the deal history, {who}, {window}. Swap of trades closed in these days; swap on trades still open is not booked yet."},
            {"label": "Fees", "amount": t["fee"], "words": owe(t["fee"], "fees"),
             "why": f"sum of fee from the deal history, {who}, {window}."},
        ]
        if lp["markup"] is not None:
            m = lp["markup"]
            lp["lines"].append({"label": "Our markup", "amount": m["commission"] + m["swap"], "words": f"We kept {m['commission'] + m['swap']:,.2f}",
                                "why": "for each deal matched to a client deal: what the client was charged in commission and swap, minus what the LP charged us (commission and swap); "
                                       f"commission {m['commission']:,.2f}, swap {m['swap']:,.2f}. All {t['deals']} deals were matched."})
        else:
            unmatched = sum(r["deals"] for r in lp["rows"] if r["client_login"] is None)
            reason = (f"{unmatched} of {t['deals']} deals could not be matched to a client deal" if t["deals"] else "no deals in these days")
            if not snap.client_match.get("read", True) or snap.client_match.get("note"):
                reason += f". {snap.client_match.get('note', '')}".rstrip()
            lp["lines"].append({"label": "Our markup", "amount": None, "words": "not available",
                                "why": f"needs every LP deal matched to the client's deal (what the client was charged minus what the LP charged us): {reason}. No number is guessed."})
        lp["lines"].append({"label": "Net", "amount": t["net"], "words": owe(t["net"], "net"), "net": True,
                            "why": "trading result + commission + swap + fees, added up. A plus is money the LP owes us, a minus is money we owe the LP."})
        if lp["counted"]:
            usd.append(lp)
    grand = _blank()
    for lp in usd:
        for key in ("deals", "profit", "commission", "swap", "fee", "net"):
            grand[key] += lp["total"][key]
        grand["lots"] = round(grand["lots"] + lp["total"]["lots"], 2)
    counted_ns = [lp["n"] for lp in usd]
    straight = sum(((direct[n]["profit"] or ZERO) + (direct[n]["commission"] or ZERO) + (direct[n]["swap"] or ZERO) + (direct[n]["fee"] or ZERO) for n in counted_ns if n in direct), ZERO)
    by_lp = sum((lp["total"]["net"] for lp in usd), ZERO)
    we_pay = sum((lp["total"]["net"] for lp in usd if lp["total"]["net"] < 0), ZERO)
    they_pay = sum((lp["total"]["net"] for lp in usd if lp["total"]["net"] > 0), ZERO)
    check = {"lp_rows": sum((lp["check"]["rows"] for lp in usd), ZERO), "lp_totals": by_lp, "deals": straight, "grand": grand["net"],
             "difference": by_lp - grand["net"], "rows_difference": sum((lp["check"]["rows"] for lp in usd), ZERO) - by_lp, "deals_difference": grand["net"] - straight}
    with_bal = [lp for lp in usd if lp["balances"]]
    bal_total = {k: sum((lp["balances"][k] for lp in with_bal), ZERO) for k in ("opening", "closing", "deposits", "withdrawals", "other", "net", "gap")}
    check["balance_gap"] = bal_total["gap"]
    check["balances_missing"] = [lp["name"] for lp in usd if not lp["balances"]]
    check["ok"] = check["balance_gap"] == 0 and check["difference"] == 0 and check["rows_difference"] == 0 and check["deals_difference"] == 0 and all(lp["check"]["difference"] == 0 and lp["check"]["total_difference"] == 0 for lp in usd)
    return {"snapshot": snap, "lps": lps, "grand": grand, "balances": bal_total, "we_pay": -we_pay, "they_pay": they_pay, "check": check,
            "not_read": [lp for lp in lps if not lp["ok"]], "other_currency": [lp for lp in lps if lp["ok"] and not lp["counted"]],
            "window": _short(snap.start, snap.end), "match": snap.client_match,
            "problems": [a["error"] for a in snap.accounts if a.get("problem")]}


# ------------------------------------------------------------------------------------------------ against the old page

def compare_old(stmt: dict, old: dict | None) -> dict:
    """The old LP page (coverage_eod, read from MT5 when it was kept) next to this statement: the totals, and every coverage account where a figure differs."""
    if not old or not old.get("rows"):
        return {"available": False, "why": "The old LP page has no kept reading for these dates, so there is nothing to compare with yet."}
    if not any(r["ok"] for r in old["rows"]):
        return {"available": False, "why": "The old LP page has no good reading of these dates yet (every account there is NOT READ or not kept). The collector has been asked: "
                                           "compare again in a few minutes. Nothing is compared against zero."}
    old_by = {r["login"]: r for r in old["rows"]}
    diffs = []
    for lp in stmt["lps"]:
        o = old_by.get(lp["login"])
        if o is None:
            diffs.append({"name": lp["name"], "login": lp["login"], "what": "not on the old page", "old": None, "new": lp["total"]["net"] if lp["ok"] else None, "difference": None})
            continue
        if not o["ok"] or not lp["ok"]:
            if o["ok"] != lp["ok"]:
                diffs.append({"name": lp["name"], "login": lp["login"], "what": "NOT READ on the old page" if lp["ok"] else "NOT READ in this statement", "old": None, "new": None, "difference": None})
            continue
        for label, key_old, key_new in (("trading result", "gross_profit", "profit"), ("commission", "commission", "commission"), ("swap", "swap", "swap"),
                                         ("fees", "fees", "fee"), ("net", "net_result", "net")):
            new_v = lp["total"][key_new]
            old_v = D(o[key_old])
            if abs(new_v - old_v) >= CENT:
                diffs.append({"name": lp["name"], "login": lp["login"], "what": label, "old": old_v, "new": new_v, "difference": new_v - old_v})
    old_total = D(old["totals"]["net_result"])
    return {"available": True, "old_total": old_total, "new_total": stmt["grand"]["net"], "difference": stmt["grand"]["net"] - old_total, "diffs": diffs}
