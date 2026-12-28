"""One IB in numbers for staff: the clients the IB brought, what those clients deposited and withdrew, the IB's rate, and what the IB earned.
Read only. Money figures are completed movements on live accounts (demo is left out), the same rule as the client page."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from clients.models import Client, Transaction

from .models import IBCommission, IBProfile

ZERO = Decimal("0")


def _day(text: str, end: bool = False):
    try:
        d = date.fromisoformat((text or "").strip())
    except ValueError:
        return None
    return timezone.make_aware(datetime.combine(d, time.max if end else time.min))


def rate_lines(ib: IBProfile) -> list[str]:
    """How this IB earns, in plain sentences."""
    lines = []
    plan = ib.plan
    if plan is None:
        return ["No rebate rule yet." + (f" The rates come from {ib.parent.code}, the IB above." if ib.parent_id else " Choose a rule to start paying commission.")]
    lines.append(f"Rebate rule: {plan.name}.")
    groups = list(plan.lines.select_related("group"))
    for l in groups:
        lines.append(f"Per lot, {l.group.name}: " + (f"{l.per_lot:.2f} USD each symbol" if l.mode == "same" else "a rate for each symbol") + ".")
    if plan.per_lot:
        lines.append(f"Per lot, all other symbols: {plan.per_lot:.2f} USD." if groups else f"Per lot: {plan.per_lot:.2f} USD on every symbol.")
    if plan.deposit_percent:
        lines.append(f"Deposit share: {plan.deposit_percent:.2f}% of each completed deposit by the IB's clients.")
    if plan.cpa_amount:
        lines.append(f"One-off: {plan.cpa_amount:.2f} USD for each client whose deposits reach {plan.cpa_min_deposit:.2f} USD.")
    if ib.parent_id:
        lines.append(f"A sub-IB under {ib.parent.code}: the IB above earns the difference between their rate and this one.")
    if ib.children.exists():
        lines.append(f"Earns the difference on {ib.children.count()} sub-IB(s) under this IB.")
    if plan.auto_payout:
        lines.append(f"Paid automatically once {plan.min_payout:.2f} USD is waiting." if plan.min_payout else "Paid automatically when the commission job runs.")
    else:
        lines.append("Payout is made by staff (automatic payout is off for this rule).")
    return lines


def overview(ib: IBProfile, date_from: str = "", date_to: str = "") -> dict:
    start, end = _day(date_from), _day(date_to, end=True)
    clients = list(ib.referrals.select_related("user").order_by("-created_at"))
    ids = [c.pk for c in clients]

    tx = Transaction.objects.filter(client_id__in=ids, status="completed", type__in=("deposit", "withdrawal")).exclude(account__kind="demo")
    pend = Transaction.objects.filter(client_id__in=ids, status="pending", type__in=("deposit", "withdrawal")).exclude(account__kind="demo")
    com = IBCommission.objects.filter(ib=ib)
    if start:
        tx, pend, com = tx.filter(requested_at__gte=start), pend.filter(requested_at__gte=start), com.filter(earned_at__gte=start)
    if end:
        tx, pend, com = tx.filter(requested_at__lte=end), pend.filter(requested_at__lte=end), com.filter(earned_at__lte=end)

    money: dict[int, dict] = {}
    for row in tx.values("client_id", "type").annotate(total=Sum("amount"), n=Count("pk")):
        money.setdefault(row["client_id"], {})[row["type"]] = (row["total"] or ZERO, row["n"])
    waiting = {r["client_id"]: r["total"] or ZERO for r in pend.filter(type="withdrawal").values("client_id").annotate(total=Sum("amount"))}
    earned_by_client = {r["source_client_id"]: (r["total"] or ZERO, r["lots"] or ZERO)
                        for r in com.filter(level=1).values("source_client_id").annotate(total=Sum("amount"), lots=Sum("lots"))}

    rows, dep_total, wd_total, funded = [], ZERO, ZERO, 0
    for c in clients:
        m = money.get(c.pk, {})
        dep, wd = m.get("deposit", (ZERO, 0))[0], m.get("withdrawal", (ZERO, 0))[0]
        earned, lots = earned_by_client.get(c.pk, (ZERO, ZERO))
        dep_total, wd_total = dep_total + dep, wd_total + wd
        funded += 1 if dep > 0 else 0
        rows.append({"client": c, "deposits": dep, "withdrawals": wd, "net": dep - wd, "waiting_wd": waiting.get(c.pk, ZERO), "lots": lots, "earned": earned})
    rows.sort(key=lambda r: (-r["deposits"], -r["lots"]))

    by_kind = []
    for kind, label in IBCommission.Kind.choices:
        part = com.filter(kind=kind).aggregate(total=Sum("amount"), lots=Sum("lots"), n=Count("pk"))
        if part["n"]:
            by_kind.append({"label": label, "total": part["total"] or ZERO, "lots": part["lots"] or ZERO, "n": part["n"]})
    everything = com.aggregate(total=Sum("amount"))["total"] or ZERO
    paid = com.filter(status=IBCommission.Status.PAID).aggregate(s=Sum("amount"))["s"] or ZERO
    pending = com.filter(status=IBCommission.Status.PENDING).aggregate(s=Sum("amount"))["s"] or ZERO
    subs = ib.descendants()
    sub_clients = Client.objects.filter(referred_by__in=subs).count() if subs else 0
    return {
        "date_from": date_from if start else "", "date_to": date_to if end else "", "filtered": bool(start or end),
        "clients": len(clients), "funded": funded, "approved": sum(1 for c in clients if c.kyc_status == "approved"),
        "deposits": dep_total, "withdrawals": wd_total, "net": dep_total - wd_total, "waiting_wd": sum(waiting.values(), ZERO),
        "earned": everything, "paid": paid, "pending": pending, "lots": sum((r["lots"] for r in rows), ZERO),
        "earned_from_clients": sum((r["earned"] for r in rows), ZERO), "by_kind": by_kind, "rows": rows, "rate_lines": rate_lines(ib), "subs": len(subs), "sub_clients": sub_clients,
    }
