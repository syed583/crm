"""LP tally for Owner and Finance: what went to the liquidity provider, what the broker kept, and whether the two agree.

A client trade counts as passed to the LP when its deal carries an LP ticket or gateway name, whatever its group is called.
Days are the MT5 server's days. Money totals are USD groups only; demo groups are left out; lots are in standard lots
(cent contracts are converted).
"""

from __future__ import annotations

from core.parsing import safe_int
import calendar
import csv
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone as dt_tz
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from clients.models import log
from core.decorators import money_role_required
from mt5.instruments import instrument, standard_lots, standard_sizes
from mt5.manager_service import ManagerServiceError, get_manager_service
from mt5.models import GroupMapping, MT5Group

from . import bridge, per_lp
from .lp import read_all
from .models import LPSnapshot, LPStatement
from .symbolmap import load_overrides

BS = chr(92)
MAX_DAYS = 93


class LPStatementForm(forms.ModelForm):
    class Meta:
        model = LPStatement
        fields = ["lp_name", "day", "lots", "result", "equity"]
        widgets = {"day": forms.DateInput(attrs={"type": "date"}), "lp_name": forms.TextInput(attrs={"placeholder": "e.g. PrimeXM"})}

    def validate_unique(self):
        pass   # entering the same provider and day again replaces the figures


def _row():
    return {"passed_lots": 0.0, "kept_lots": 0.0, "passed_result": 0.0, "kept_result": 0.0, "lp_lots": 0.0, "lp_result": 0.0, "trades": 0}


def compute(start: date | None, end: date | None) -> dict:
    out = {"error": "", "start": start, "end": end, "totals": _row(), "symbols": [], "groups": [], "coverage": [], "open": [],
           "checks": [], "gateways": [], "other_ccy": [], "statements": [], "lp": {}, "lp_accounts": [], "providers": [], "bridge_error": "", "per_lp": []}
    load_overrides()
    mappings = {m.group.name: m for m in GroupMapping.objects.select_related("group")}
    currency = {g.name: (g.currency or "USD").upper() for g in MT5Group.objects.all()}
    try:
        with get_manager_service() as svc:
            contracts = svc.contract_sizes()
            now = svc.server_time()
            today = datetime.fromtimestamp(now, dt_tz.utc).date()
            end = min(end or today, today)
            start = max(min(start or end - timedelta(days=6), end), end - timedelta(days=MAX_DAYS - 1))
            out["start"], out["end"] = start, end
            frm, to = calendar.timegm(start.timetuple()), calendar.timegm(end.timetuple()) + 86399
            users = {u.login: u for u in svc.users_in_group("*")}
            deals = svc.deals_in_group("*", frm, to)
            positions = svc.positions_in_group("*")

            def is_coverage(group):
                m = mappings.get(group)
                return bool(m and m.kind == "coverage") or group.lower().startswith("coverage")

            def is_demo(group):
                m = mappings.get(group)
                return bool(m and m.kind == "demo") or group.lower().startswith("demo")

            cov_logins = [l for l, u in users.items() if is_coverage(u.group)]
            states = svc.account_states(cov_logins) if cov_logins else {}
            oldest = max(min([p.opened_at for p in positions if p.opened_at] + [frm]), now - MAX_DAYS * 86400)
            found, out["bridge_error"] = bridge.load(now, min(oldest, frm))
            if found is not None:
                bridge.apply(deals, found)
            # how much of each open position went to the LP: look at its opening deal
            routed = {d.position_id: bridge.share_passed(d, found) for d in deals if d.action in (0, 1) and d.entry == 0}
            went = {d.position_id: per_lp.where_to(d, found) for d in deals if d.action in (0, 1) and d.entry == 0}
            missing = defaultdict(list)
            for p in positions:
                if p.ticket not in routed and p.login in users:
                    missing[p.login].append(p)
            for login, plist in missing.items():
                oldest = min((p.opened_at for p in plist if p.opened_at), default=frm)
                mine = svc.deals(login, oldest - 86400, now + 86400)
                if found is not None:
                    bridge.apply(mine, found)
                for d in mine:
                    if d.action in (0, 1) and d.entry == 0:
                        routed[d.position_id] = bridge.share_passed(d, found)
                        went[d.position_id] = per_lp.where_to(d, found)
    except ManagerServiceError as exc:
        out["error"] = str(exc)
        return out

    standard = standard_sizes(contracts)

    def lots_of(symbol, lots):
        return standard_lots(symbol, lots, contracts.get(symbol), standard)

    symbols, groups = defaultdict(_row), defaultdict(_row)
    cov = {l: {"login": l, "name": users[l].name, "group": users[l].group, "lots": 0.0, "result": 0.0, "money_in_out": 0.0, "trades": 0} for l in cov_logins}
    gateways, other_ccy = Counter(), Counter()
    unrouted_a, routed_b, unset = Counter(), Counter(), Counter()
    total = out["totals"]
    sent, bridge_profit = Counter(), 0.0
    by_gateway = Counter()      # (gateway, instrument) -> lots sent outside the bridge
    sent_by_symbol, client_open, lp_open, gateway_account, bridge_account = Counter(), Counter(), Counter(), {}, {}
    coverage_traded = defaultdict(lambda: [0.0, 0.0])      # (MT5 coverage account, symbol) -> [lots, result]
    for d in deals:
        user = users.get(d.login)
        if user is None:
            continue
        group = user.group
        result = d.profit + d.swap + d.commission + d.fee
        if d.login in cov:
            if d.action in (0, 1):
                c, s = cov[d.login], symbols[instrument(d.symbol)]
                lots = lots_of(d.symbol, d.volume_lots)
                c["lots"] += lots; c["result"] += result; c["trades"] += 1
                cell = coverage_traded[(f"MT5 coverage {d.login}", instrument(d.symbol))]
                cell[0] += lots; cell[1] += result
                s["lp_lots"] += lots; s["lp_result"] += result
            elif d.action == 2:
                cov[d.login]["money_in_out"] += d.profit
            continue
        if d.action not in (0, 1) or is_demo(group):
            continue
        share = bridge.share_passed(d, found)
        lots = lots_of(d.symbol, d.volume_lots)
        usd = currency.get(group, "USD") == "USD"
        if not usd:
            other_ccy[currency[group]] += 1
        for row in (total, symbols[instrument(d.symbol)], groups[group]):
            row["trades"] += 1
            for side, part in (("passed", share), ("kept", 1 - share)):
                row[side + "_lots"] += lots * part
                if usd:
                    row[side + "_result"] += result * part
        route = found.get(d.ticket) if found else None
        if route:                     # the bridge's own figure for what the broker made, and where the lots went
            if usd:
                bridge_profit += route["a_profit"] + route["b_profit"]
            for name, raw in route["lps"].items():
                sent[name] += lots_of(d.symbol, raw)
                sent_by_symbol[(name, instrument(d.symbol))] += lots_of(d.symbol, raw)
        elif share:
            if found is not None:
                by_gateway[(d.gateway or "ticket only", instrument(d.symbol))] += lots
            else:
                sent[d.gateway or "ticket only, no gateway name"] += lots
        if share:
            gateways[d.gateway or "ticket only, no gateway name"] += 1
        m = mappings.get(group)
        book = m.book if m else ""
        if book == "A" and share < 0.999:
            unrouted_a[group] += lots * (1 - share)
        elif book == "B" and share > 0.001:
            routed_b[group] += lots * share
        elif not book:
            unset[group] += lots

    for c in cov.values():
        st = states.get(c["login"])
        mine = [p for p in positions if p.login == c["login"]]
        c.update(balance=st.balance if st else users[c["login"]].balance, equity=st.equity if st else users[c["login"]].equity,
                 floating=sum(p.profit for p in mine), positions=len(mine))
    out["coverage"] = sorted(cov.values(), key=lambda c: c["login"])

    statements = list(LPStatement.objects.filter(day__gte=out["start"], day__lte=out["end"]))
    out["statements"] = statements
    if statements:   # the providers' own figures replace the MT5 coverage columns
        for row in symbols.values():
            row["lp_lots"] = row["lp_result"] = 0.0
        for st in statements:
            for name, (lots, result) in st.by_symbol.items():
                symbols[name]["lp_lots"] += lots
                symbols[name]["lp_result"] += result
    cov_lots = sum(c["lots"] for c in cov.values())
    cov_result = sum(c["result"] for c in cov.values())
    if statements:
        source, lp_lots, lp_result = "LP statements", float(sum(s.lots for s in statements)), float(sum(s.result for s in statements))
    else:
        source, lp_lots, lp_result = "MT5 coverage accounts", cov_lots, cov_result
    passed = total["passed_lots"]
    known = bool(statements) or any(c["trades"] for c in cov.values())
    gap = passed - lp_lots
    complete = known and abs(gap) <= max(0.02 * passed, 0.01)
    b_gain = -total["kept_result"]
    # a result worked out from only part of the LP side would be badly wrong, so none is given until the lots match
    a_gain = lp_result - total["passed_result"] if complete else None
    out["lp"] = {"source": source, "known": known, "complete": complete, "lots": lp_lots, "result": lp_result, "gap": gap,
                 "b_gain": b_gain, "a_gain": a_gain, "total": b_gain + a_gain if a_gain is not None else None,
                 "passed_share": 100.0 * passed / (passed + total["kept_lots"]) if passed + total["kept_lots"] else 0.0,
                 "bridge": found is not None}
    unmatched = []
    if found is not None:
        # B-book profit is the other side of the clients' result on kept lots. The bridge's own profit figure is shown as
        # one number: on split groups it spreads the broker's share over both rows, so it cannot be divided by book.
        out["lp"].update(a_gain=None, b_gain=-total["kept_result"], total=None, bridge_profit=bridge_profit)
        known_as = bridge.aliases()
        accounts = defaultdict(lambda: {"lots": 0.0, "result": 0.0, "traded": set()})
        for st in statements:
            accounts[st.lp_name]["traded"] |= set(st.by_symbol)
            accounts[st.lp_name]["lots"] += float(st.lots)
            accounts[st.lp_name]["result"] += float(st.result)
        for c in cov.values():
            accounts[f"MT5 coverage {c['login']}"] = {"lots": c["lots"], "result": c["result"], "traded": set()}
        # lots that left through an MT5 gateway rather than the bridge go to the one LP account that traded that instrument
        via, loose = defaultdict(float), Counter()
        for (gateway, name), lots in by_gateway.items():
            holders = [a for a, v in accounts.items() if name in v["traded"]]
            if len(holders) == 1:
                via[holders[0]] += lots
                gateway_account[(gateway, name)] = holders[0]
            else:
                loose[(gateway, name)] += lots
        left = dict(accounts)

        def row(name, lots, hit, extra):
            mine = left.pop(hit) if hit else None
            total_sent = lots + extra
            if hit and name != "MT5 gateway":
                bridge_account[name] = hit
            out["providers"].append({"name": name, "sent": total_sent, "gateway": extra, "account": hit or "", "lots": mine["lots"] if mine else None,
                                     "result": mine["result"] if mine else None, "difference": total_sent - mine["lots"] if mine else None})
            if mine is None or abs(total_sent - mine["lots"]) > max(0.02 * total_sent, 0.05):
                unmatched.append(f"{name}: {total_sent:.2f} lots sent, " + (f"{hit} shows {mine['lots']:.2f}" if mine else "no account of theirs is connected"))

        for name, lots in sent.most_common():
            hit = next((a for a in left if bridge.lp_name_matches(name, a, known_as.get(a, ""))), None)
            row(name, lots, hit, via.pop(hit, 0.0) if hit else 0.0)
        for account, extra in list(via.items()):
            row("MT5 gateway", 0.0, account, extra)
        for (gateway, name), lots in loose.most_common():
            row(f"Symbol {name} (sent by gateway {gateway})", 0.0, None, lots)
        for account, v in list(left.items()):
            if v["lots"]:
                out["providers"].append({"name": "-", "sent": 0.0, "gateway": 0.0, "account": account, "lots": v["lots"], "result": v["result"], "difference": -v["lots"]})

    # open positions right now: what clients hold that went to the LP, against what the coverage accounts hold
    now_rows = defaultdict(lambda: {"passed": 0.0, "kept": 0.0, "coverage": 0.0})
    for p in positions:
        user = users.get(p.login)
        if user is None or (p.login not in cov and is_demo(user.group)):
            continue
        signed = lots_of(p.symbol, p.volume_lots) * (1 if p.side == "buy" else -1)
        if p.login in cov:
            now_rows[instrument(p.symbol)]["coverage"] += signed
            lp_open[(f"MT5 coverage {p.login}", instrument(p.symbol))] += signed
        else:
            part = routed.get(p.ticket, 0.0)
            now_rows[instrument(p.symbol)]["passed"] += signed * part
            now_rows[instrument(p.symbol)]["kept"] += signed * (1 - part)
            for where, fraction in went.get(p.ticket, {}).items():
                client_open[(where, instrument(p.symbol))] += signed * fraction
    snapshots = list(LPSnapshot.objects.all())
    stale = []
    for snap in snapshots:
        mine = [x for x in statements if x.lp_name == snap.lp_name]
        out["lp_accounts"].append({"snap": snap, "lots": sum(x.lots for x in mine), "result": sum(x.result for x in mine), "money": sum(x.money for x in mine)})
        if snap.error or not snap.read_at or timezone.now() - snap.read_at > timedelta(minutes=30):
            stale.append(f"{snap.lp_name}: {snap.error or 'not read in the last 30 minutes'}")
            continue
        for p in snap.positions:
            signed = p["standard_lots"] * (1 if p["side"] == "buy" else -1)
            now_rows[p["instrument"]]["coverage"] += signed
            lp_open[(snap.lp_name, p["instrument"])] += signed
    if found is not None:
        out["per_lp"] = per_lp.build(sent=sent_by_symbol, by_gateway=by_gateway, gateway_account=gateway_account, bridge_account=bridge_account,
                                     statements=statements, lp_open=lp_open, client_open=client_open,
                                     coverage=coverage_traded, accounts=[f"MT5 coverage {login}" for login in cov])
    out["open"] = sorted(({"symbol": k, **v, "difference": v["passed"] - v["coverage"]} for k, v in now_rows.items()),
                         key=lambda r: -abs(r["difference"]))

    out["symbols"] = sorted(({"symbol": k, **v} for k, v in symbols.items()), key=lambda r: -(r["passed_lots"] + r["kept_lots"]))
    out["groups"] = sorted(({"group": k, "book": (mappings[k].get_book_display() if k in mappings and mappings[k].book else "not set"), **v}
                            for k, v in groups.items()), key=lambda r: -(r["passed_lots"] + r["kept_lots"]))
    out["gateways"] = gateways.most_common()
    out["other_ccy"] = sorted(other_ccy.items())

    def check(title, found, what):
        out["checks"].append({"title": title, "ok": not found, "what": what, "rows": found})

    def top(counter):
        return [f"{g}: {v:.2f} lots" for g, v in counter.most_common(8)]

    check("A-book groups: every trade reached the LP", top(unrouted_a), f"{sum(unrouted_a.values()):.2f} lots on A-book groups were not passed on")
    check("B-book groups: nothing sent to the LP", top(routed_b), f"{sum(routed_b.values()):.2f} lots on B-book groups were passed to an LP")
    check("Every trading group has a book set", top(unset), f"{len(unset)} group(s) traded with no book set")
    if found is not None:
        check("Each LP's account shows what the bridge sent", unmatched, f"{len(unmatched)} provider(s) do not match or have no account connected")
    else:
        check("LP figures match the volume passed", [] if complete else [f"passed {passed:.2f} lots, {source} show {lp_lots:.2f} lots"],
              "No LP figures for these days yet" if not known else f"{gap:.2f} lots are not covered by {source}")
    open_gaps = [f"{r['symbol']}: clients passed {r['passed']:.2f}, coverage holds {r['coverage']:.2f}" for r in out["open"] if abs(r["difference"]) >= 0.005]
    check("Open positions are covered", open_gaps[:12], f"{len(open_gaps)} instrument(s) differ")
    if snapshots:
        check("LP terminals are being read", stale, "Open their terminal, or the figures below are old")
    return out


def _date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _csv(data) -> HttpResponse:
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="lp-tally-{data["start"]}-to-{data["end"]}.csv"'
    w = csv.writer(response)
    heads = ["passed lots", "LP lots (MT5 coverage)", "kept lots", "clients' result passed", "clients' result kept", "coverage result"]
    keys = ["passed_lots", "lp_lots", "kept_lots", "passed_result", "kept_result", "lp_result"]
    w.writerow(["instrument"] + heads)
    for r in data["symbols"]:
        w.writerow([r["symbol"]] + [round(r[k], 2) for k in keys])
    w.writerow([])
    w.writerow(["liquidity provider", "symbol", "lots sent", "lots in LP account", "difference", "LP profit", "clients open there", "LP holds", "not covered"])
    num = lambda v: "" if v is None else round(v, 2)
    for g in data["per_lp"]:
        for r in g["rows"]:
            w.writerow([g["name"], r["symbol"]] + [num(r[k]) for k in ("sent", "there", "difference", "result", "clients", "holds", "uncovered")])
    w.writerow([])
    w.writerow(["group", "book", "passed lots", "kept lots", "clients' result passed", "clients' result kept"])
    for r in data["groups"]:
        w.writerow([r["group"], r["book"]] + [round(r[k], 2) for k in ("passed_lots", "kept_lots", "passed_result", "kept_result")])
    return response


@money_role_required
def tally(request):
    if request.method == "POST":
        if request.POST.get("action") == "read":
            lines = read_all()
            messages.info(request, "; ".join(lines) if lines else "No LP terminal is set up in .env.")
        elif request.POST.get("action") == "delete":
            gone = LPStatement.objects.filter(pk=safe_int(request.POST.get("id"), 0)).first()
            if gone:
                log("lp_statement_removed", actor=request.user, request=request, detail=str(gone))
                gone.delete()
        else:
            form = LPStatementForm(request.POST)
            if form.is_valid():
                d = form.cleaned_data
                LPStatement.objects.update_or_create(lp_name=d["lp_name"].strip(), day=d["day"], defaults={
                    "lots": d["lots"], "result": d["result"], "equity": d["equity"], "money": 0, "by_symbol": {}, "source": "typed", "entered_by": request.user})
                log("lp_statement_entered", actor=request.user, request=request, detail=f"{d['lp_name']} {d['day']} lots {d['lots']} result {d['result']}")
                messages.success(request, "LP figures saved.")
            else:
                messages.error(request, "Not saved: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in form.errors.items()))
        return redirect(request.get_full_path())
    data = compute(_date(request.GET.get("from")), _date(request.GET.get("to")))
    if request.GET.get("csv") == "1" and not data["error"]:
        return _csv(data)
    anchor = data["end"] or date.today()
    ranges = [("Today", anchor, anchor), ("7 days", anchor - timedelta(days=6), anchor), ("30 days", anchor - timedelta(days=29), anchor),
              ("This month", anchor.replace(day=1), anchor)]
    return render(request, "portal/tally.html", {**data, "form": LPStatementForm(initial={"day": anchor}), "ranges": ranges})
