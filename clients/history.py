"""One MT5 account's history for the admin: every trade, and every balance, credit and bonus entry with who made it and when."""

from __future__ import annotations

import csv
import time
from datetime import datetime, timezone as dt_tz

from django.http import HttpResponse

from core.parsing import safe_int, spreadsheet_row
from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import ServerOperation, Transaction

PERIODS = (7, 30, 90, 365)
SHOW = 300      # rows on screen; the CSV has them all

MOVES = {2: ("Deposit", "Withdrawal"), 3: ("Credit added", "Credit removed"), 4: ("Charge", "Charge"), 5: ("Correction", "Correction"),
         6: ("Bonus added", "Bonus removed"), 7: ("Commission", "Commission")}


def who_added(tickets: list[int]) -> dict[int, tuple[str, str]]:
    """{MT5 deal: (who did it, reference)} for the movements made through the CRM."""
    name = lambda user: (user.get_full_name() or user.username) + " (CRM)" if user else "the CRM, automatically"
    out = {t.mt5_deal: (name(t.reviewed_by or t.requested_by), t.reference)
           for t in Transaction.objects.filter(mt5_deal__in=tickets).select_related("reviewed_by", "requested_by")}
    out.update({o.ticket: (name(o.actor), o.reference) for o in ServerOperation.objects.filter(ticket__in=tickets).select_related("actor")})
    return out


def _when(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, dt_tz.utc)      # MT5 stores server time as the number, so this reads as server time


def read(login: int, days: int) -> dict:
    """The trades and the money entries of one login over the last `days` days, newest first."""
    now = int(time.time())
    with get_manager_service() as svc:
        deals = svc.deals(login, now - days * 86400, now + 86400)
    deals.sort(key=lambda d: (-d.time, -d.ticket))
    trades = [d for d in deals if d.action in (0, 1)]
    moves = [d for d in deals if d.action not in (0, 1)]
    records = who_added([d.ticket for d in moves])
    money = []
    for d in moves:
        words = MOVES.get(d.action, ("Other", "Other"))
        by, reference = records.get(d.ticket) or (f"MT5 Manager, login {d.dealer}" if d.dealer else "MT5, no CRM record", d.comment)
        money.append({"when": _when(d.time), "deal": d.ticket, "what": words[0] if d.profit >= 0 else words[1], "amount": d.profit,
                      "by": by, "reference": reference or d.comment, "comment": d.comment, "action": d.action, "in_crm": d.ticket in records})
    rows = [{"when": _when(d.time), "deal": d.ticket, "position": d.position_id, "symbol": d.symbol, "side": "Buy" if d.action == 0 else "Sell",
             "stage": ("In", "Out", "In/Out", "Out by")[d.entry] if 0 <= d.entry <= 3 else "", "lots": d.volume_lots, "price": d.price, "profit": d.profit,
             "commission": d.commission, "swap": d.swap, "net": d.profit + d.commission + d.swap, "lp": d.gateway} for d in trades]
    total = lambda action, sign: round(sum(m["amount"] for m in money if m["action"] == action and (m["amount"] > 0) == (sign > 0)), 2)
    return {
        "days": days, "money": money, "trades": rows,
        "sum": {"deposits": total(2, 1), "withdrawals": -total(2, -1), "credit_added": total(3, 1), "credit_removed": -total(3, -1),
                "bonus": round(sum(m["amount"] for m in money if m["action"] == 6), 2),
                "trade_count": len(rows), "closed": sum(1 for r in rows if r["stage"] in ("Out", "In/Out", "Out by")),
                "lots": round(sum(r["lots"] for r in rows if r["stage"] in ("Out", "In/Out", "Out by")), 2),
                "net": round(sum(r["net"] for r in rows), 2)},
        "shown_money": money[:SHOW], "shown_trades": rows[:SHOW],
    }


def period_of(request) -> int:
    days = safe_int(request.GET.get("days"), 30, 1)
    return days if days in PERIODS else 30


def context(request, login: int) -> dict:
    """What the history section needs, or an error sentence when MT5 cannot be asked."""
    days = period_of(request)
    try:
        return {"history": read(login, days), "history_error": "", "periods": PERIODS, "days": days}
    except ManagerServiceError as exc:
        return {"history": None, "history_error": str(exc), "periods": PERIODS, "days": days}


def csv_response(request, login: int, data: dict) -> HttpResponse:
    kind = request.GET.get("csv")
    out = HttpResponse(content_type="text/csv")
    out["Content-Disposition"] = f'attachment; filename="{login}-{kind}-{data["days"]}d.csv"'
    w = csv.writer(out)
    if kind == "money":
        w.writerow(["date (server time)", "deal", "what", "amount", "added by", "reference", "MT5 comment", "made through the CRM"])
        for m in data["money"]:
            w.writerow(spreadsheet_row([f"{m['when']:%Y-%m-%d %H:%M:%S}", m["deal"], m["what"], m["amount"], m["by"], m["reference"], m["comment"], "yes" if m["in_crm"] else "no"]))
    else:
        w.writerow(["date (server time)", "deal", "position", "symbol", "side", "in/out", "lots", "price", "profit", "commission", "swap", "net", "LP"])
        for t in data["trades"]:
            w.writerow(spreadsheet_row([f"{t['when']:%Y-%m-%d %H:%M:%S}", t["deal"], t["position"], t["symbol"], t["side"], t["stage"], t["lots"], t["price"],
                                        t["profit"], t["commission"], t["swap"], round(t["net"], 2), t["lp"]]))
    return out
