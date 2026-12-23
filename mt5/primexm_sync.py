"""PrimeXM B2B account: the fetch (daily and weekly jobs), the stored rows, the daily statement written to the database. Read only at PrimeXM.

The fetch runs tools/primexm/PxmReader.exe, which uses the PrimeXM C# SDK with the PXM_RABBIT_* and PXM_XSERVER_* settings of .env. This module never reads, prints or stores those
settings: it passes the path of the .env file and nothing else. The statement logic is mt5/primexm_statement.py (one version, also used by the command that reads an export).
The LP page reads only the tables written here (mt5/primexm_page.py): it never calls PrimeXM.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings as dj_settings
from django.db import transaction

from mt5 import primexm_statement as ps
from mt5.models import PrimexmDay, PrimexmExportRow, PrimexmFetch, PrimexmImport, PrimexmPosition, PrimexmRow

log = logging.getLogger("mt5.primexm")
OVERLAP = timedelta(days=2)               # a daily run asks again for the last two days: rows already stored are skipped, so nothing is added twice
WEEKLY_DAYS = 14
STALE_AFTER_DAYS = 3
TYPES = {0: "API", 1: "SWAP", 2: "PL", 5: "COMMISSION"}       # the type number of a PrimeXM wallet row, as the portal export names them (seen on every row of the account)


class PrimexmError(Exception):
    pass


def scrub(text, environ=None) -> str:
    """The text with every value of a PXM_ / PRIMEXM_ setting replaced by ***: nothing from .env can reach the job log, the database or the page."""
    env = os.environ if environ is None else environ
    text = str(text)
    for key, value in env.items():
        if key.startswith(("PXM_", "PRIMEXM_")) and len(str(value)) >= 4 and key not in ("PRIMEXM_ACCOUNT", "PRIMEXM_OPENING", "PRIMEXM_OPENING_LABEL", "PRIMEXM_FUNDED_THROUGH", "PRIMEXM_READER"):
            text = text.replace(str(value), "***")
    return text


def configured(environ=None) -> tuple[dict | None, str]:
    """The PrimeXM statement settings from .env (names only here; the opening and its label are settings, never code). Returns (settings, problem)."""
    env = os.environ if environ is None else environ
    account = (env.get("PRIMEXM_ACCOUNT") or "").strip()
    opening_text = (env.get("PRIMEXM_OPENING") or "").strip()
    if not account or not opening_text:
        return None, "PRIMEXM_ACCOUNT and PRIMEXM_OPENING (date:amount, for example 2026-09-01:49886.56) are not set in .env"
    try:
        day, amount = opening_text.split(":", 1)
        opening_day, opening = date.fromisoformat(day.strip()), Decimal(amount.strip().replace(",", ""))
        funded = date.fromisoformat((env.get("PRIMEXM_FUNDED_THROUGH") or day).strip())
    except (ValueError, InvalidOperation):
        return None, "PRIMEXM_OPENING must be date:amount, and PRIMEXM_FUNDED_THROUGH a date (YYYY-MM-DD)"
    label = (env.get("PRIMEXM_OPENING_LABEL") or "entered by user").strip()
    return {"account": account, "opening_day": opening_day, "opening": opening, "funded_through": funded, "label": label}, ""


def opening_title(cfg: dict) -> str:
    d = cfg["opening_day"]
    return f"Opening as of {d.day} {d:%b %Y} ({cfg['label']})"


class Reader:
    """tools/primexm/PxmReader.exe, run as a program. Only the path of the .env file is handed over; the program reads the PXM_ settings itself and never prints them."""

    def __init__(self, exe: str | None = None, env_file: str | None = None, timeout: int = 1500, environ=None):
        env = os.environ if environ is None else environ
        base = Path(dj_settings.BASE_DIR)
        self.exe = str(exe or env.get("PRIMEXM_READER") or base / "tools" / "primexm" / "bin" / "PxmReader.exe")
        self.env_file = str(env_file or base / ".env")
        self.timeout = timeout
        self.environ = env

    def _run(self, *args) -> list[dict]:
        if not Path(self.exe).exists():
            raise PrimexmError("the PrimeXM reader is not built on this computer (run: powershell -File tools\\primexm\\build.ps1)")
        try:
            done = subprocess.run([self.exe, "--env", self.env_file, *map(str, args)], capture_output=True, text=True, timeout=self.timeout, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise PrimexmError("the PrimeXM reader did not finish in time") from None
        if done.returncode != 0:
            raise PrimexmError(scrub((done.stderr or done.stdout or f"the reader stopped with code {done.returncode}").strip()[:500], self.environ))
        return [json.loads(line, parse_float=Decimal) for line in done.stdout.splitlines() if line.strip().startswith("{")]

    def account(self, name: str) -> dict | None:
        return next((a for a in self._run("accounts") if a["account"] == name), None)

    def wallet(self, name: str, from_ms: int, to_ms: int) -> list[dict]:
        return self._run("wallet-walk", name, from_ms, to_ms)

    def positions(self, name: str, from_ms: int, to_ms: int) -> list[dict]:
        return self._run("positions", name, from_ms, to_ms)


def _dt(ms) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def wallet_model(account: str, w: dict) -> PrimexmRow:
    return PrimexmRow(account=account, seq=int(w["seq"]), time=_dt(w["time"]), wallet=w["source"], type=TYPES.get(int(w["type"]), f"TYPE{int(w['type'])}"), currency=w.get("currency", ""),
                      balance=Decimal(str(w["balance"])), comment=(w.get("comment") or "")[:300], ticket=(w.get("comment2") or "")[:40],
                      prev=int(w["prev"]), position_seq=int(w.get("position_sequence", -1)))


def position_model(account: str, p: dict) -> PrimexmPosition:
    return PrimexmPosition(account=account, seq=int(p["seq"]), time=_dt(p["time"]), symbol=(p.get("symbol") or "")[:40], mode=int(p.get("mode", 0)), comment=(p.get("comment") or "")[:300])


def fill_amounts(account: str) -> None:
    """Works out the change of every stored row from the balances (PrimeXM's `Amount` is the balance as text, not the change) and how many hidden rows it includes. Deterministic:
    the same rows always give the same figures, so a second run changes nothing."""
    rows = list(PrimexmRow.objects.filter(account=account).order_by("seq"))
    dicts = [{"seq": r.seq, "wallet": r.wallet, "balance": r.balance, "prev": r.prev} for r in rows]
    ps.amounts(dicts, ps.hidden_seqs([r.seq for r in rows], PrimexmPosition.objects.filter(account=account).values_list("seq", flat=True)))
    changed = []
    for r, d in zip(rows, dicts):
        if r.amount != d["amount"] or r.hidden_before != d["hidden_before"]:
            r.amount, r.hidden_before = d["amount"], d["hidden_before"]
            changed.append(r)
    PrimexmRow.objects.bulk_update(changed, ["amount", "hidden_before"], batch_size=500)


def _window(kind: str, account: str, cfg: dict, now: datetime) -> datetime:
    """Where this run starts: a weekly run replaces the last 14 days (from midnight UTC); a daily run starts two days before the newest stored row (or at the opening date the first time)."""
    if kind == PrimexmFetch.WEEKLY:
        return datetime.combine((now - timedelta(days=WEEKLY_DAYS)).date(), datetime.min.time(), tzinfo=timezone.utc)
    newest = PrimexmRow.objects.filter(account=account).order_by("-time").values_list("time", flat=True).first()
    if newest:
        return newest - OVERLAP
    return datetime.combine(cfg["opening_day"], datetime.min.time(), tzinfo=timezone.utc)


def inbox_dir(environ=None) -> Path:
    env = os.environ if environ is None else environ
    return Path(env.get("PRIMEXM_INBOX") or Path(dj_settings.BASE_DIR) / "local_reports" / "primexm" / "inbox")


def _unique(folder: Path, name: str) -> Path:
    target = folder / name
    n = 1
    while target.exists():
        target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return target


def import_inbox(account: str, inbox: Path, now: datetime) -> dict:
    """Imports every new CSV of the inbox (the PrimeXM wallet export: Account, Seq, Prev, Time, Wallet, Type, Currency, Balance, Amount, Comment, Comment 2, Position Seq) and moves it
    to inbox\\done. A file whose content was imported before (same SHA-256) is moved to done and not imported again. A file that cannot be read stays in the inbox and is reported.
    Returns {files, new_rows, duplicates, errors, empty}."""
    import hashlib
    import shutil
    info = {"files": [], "new_rows": 0, "duplicates": [], "errors": [], "empty": False}
    inbox.mkdir(parents=True, exist_ok=True)
    done = inbox / "done"
    files = sorted(f for f in inbox.iterdir() if f.is_file() and f.suffix.lower() == ".csv")
    info["empty"] = not files
    for f in files:
        try:
            data = f.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if PrimexmImport.objects.filter(sha256=digest).exists():
                done.mkdir(exist_ok=True)
                shutil.move(str(f), _unique(done, f.name))
                info["duplicates"].append(f.name)
                continue
            rows = ps.parse_export(data.decode("utf-8-sig"))
            if not rows:
                raise ValueError("the file has no rows")
            others = {r["account"] for r in rows} - {account}
            if others:
                raise ValueError(f"the file is for another account ({len(others)} other account name(s) in it), not {account}")
            models_ = [PrimexmExportRow(account=account, seq=r["seq"], time=r["time"], wallet=r["wallet"], type=r["type"], currency=r["currency"], balance=r["balance"], amount=r["amount"],
                                        comment=r["comment"][:300], ticket=r["ticket"][:40], prev=r["prev"], position_seq=r["position_seq"]) for r in rows]
            with transaction.atomic():
                before = PrimexmExportRow.objects.filter(account=account).count()
                PrimexmExportRow.objects.bulk_create(models_, batch_size=500, update_conflicts=True, unique_fields=["account", "seq"],
                                                     update_fields=["time", "wallet", "type", "currency", "balance", "amount", "comment", "ticket", "prev", "position_seq"])
                new = PrimexmExportRow.objects.filter(account=account).count() - before
                PrimexmImport.objects.create(sha256=digest, filename=f.name[:200], account=account, imported_at=now, rows=len(rows), rows_new=new, first_day=rows[0]["time"].date(),
                                             last_day=rows[-1]["time"].date())
            done.mkdir(exist_ok=True)
            shutil.move(str(f), _unique(done, f.name))
            info["files"].append(f.name)
            info["new_rows"] += new
        except Exception as exc:                  # the file stays where it is and the problem is on the page and in the log
            info["errors"].append(f"{f.name}: {scrub(exc)}")
            log.error("PrimeXM export %s not imported: %s", f.name, exc)
    return info


def run(kind: str = PrimexmFetch.MANUAL, reader=None, now: datetime | None = None, environ=None, inbox: Path | None = None) -> PrimexmFetch:
    """One run: import the export files of the inbox, then fetch the API (balance check). On an API failure the data already stored stays as it was and the failure is written to the
    log and to the fetch row. Running it twice gives the same data."""
    given = now
    now = now or datetime.now(timezone.utc)
    cfg, problem = configured(environ)
    fetch = PrimexmFetch(account=(cfg or {}).get("account", ""), kind=kind, started_at=now)
    imported = {"files": [], "new_rows": 0, "duplicates": [], "errors": [], "empty": False}
    try:
        if not cfg:
            raise PrimexmError(problem)
        imported = import_inbox(cfg["account"], inbox or inbox_dir(environ), now)
        if imported["empty"]:
            log.warning("PrimeXM inbox is empty: no export arrived")
        reader = reader or Reader(environ=environ)
        account = cfg["account"]
        live = reader.account(account)
        if live is None:
            raise PrimexmError(f"PrimeXM does not list the account {account} for this login")
        start = _window(kind, account, cfg, now)
        wallet = [wallet_model(account, w) for w in reader.wallet(account, _ms(start), _ms(now))]
        positions = [position_model(account, p) for p in reader.positions(account, _ms(start), _ms(now))]
        fetch.window_from = start
        live_balance = Decimal(str(live["balance"])) if live.get("balance") is not None else None
        with transaction.atomic():                # everything or nothing: a run that stops half way leaves the old data as it was
            rows_before, pos_before = PrimexmRow.objects.filter(account=account).count(), PrimexmPosition.objects.filter(account=account).count()
            if kind == PrimexmFetch.WEEKLY:          # the last 14 days are replaced by what PrimeXM says now (late corrections)
                PrimexmRow.objects.filter(account=account, time__gte=start).delete()
                PrimexmPosition.objects.filter(account=account, time__gte=start).delete()
            PrimexmRow.objects.bulk_create(wallet, ignore_conflicts=True, batch_size=500)
            PrimexmPosition.objects.bulk_create(positions, ignore_conflicts=True, batch_size=500)
            fill_amounts(account)
            fetch.wallet_total, fetch.position_total = PrimexmRow.objects.filter(account=account).count(), PrimexmPosition.objects.filter(account=account).count()
            fetch.wallet_added, fetch.position_added = fetch.wallet_total - rows_before, fetch.position_total - pos_before
            fetch.live_balance = live_balance
            rebuild(fetch, cfg, now, live_balance)
        fetch.ok = True
    except Exception as exc:                      # keep the last good data: nothing above was committed
        fetch.ok, fetch.error = False, scrub(f"{type(exc).__name__}: {exc}" if not isinstance(exc, PrimexmError) else exc, environ)
        fetch.wallet_added = fetch.position_added = 0
        fetch.closing = fetch.difference = fetch.reconciles = fetch.live_balance = None
        fetch.summary = {}
        log.error("PrimeXM %s fetch failed: %s", kind, fetch.error)
        if cfg and imported["new_rows"]:          # the export files that arrived are good data: the days are rebuilt from them, without the balance check
            try:
                with transaction.atomic():
                    rebuild(fetch, cfg, now, None)
            except Exception as exc2:
                log.error("PrimeXM statement not rebuilt: %s", scrub(exc2, environ))
    fetch.summary = dict(fetch.summary or {}, inbox={k: v for k, v in imported.items()})
    fetch.finished_at = datetime.now(timezone.utc) if given is None else now
    fetch.save()
    return fetch


def api_closing(account: str, day: date, rows_by_wallet: dict) -> Decimal | None:
    """What the account balance was at the end of `day` (UTC) according to the API rows, or None when the API cannot say. A wallet's balance at that moment is the balance of its last row
    read, and that is exact only when the next row read of the same wallet names it as its predecessor (`prev`): nothing hidden lies between. A wallet with no row yet counts 0 when
    its first row read says it is the first."""
    if not rows_by_wallet:
        return None                                  # no API row at all: it has nothing to say about any day
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    total = Decimal("0")
    for chain in rows_by_wallet.values():
        before = [r for r in chain if r.time < end]
        after = next((r for r in chain if r.time >= end), None)
        last = before[-1] if before else None
        if after is None:
            if last is None:
                continue
            return None
        if after.prev != (last.seq if last else -1):
            return None
        total += last.balance if last else Decimal("0")
    return total


def rebuild(fetch: PrimexmFetch, cfg: dict, now: datetime, live_balance: Decimal | None) -> dict | None:
    """The daily statement, written to the database. The split of each day (profit, commission, swap, deposits, withdrawals, compensation) comes from the imported export rows, with the
    same `build` as the command that reads an export. The API rows only check the closing. A day no export covers is EXPORT MISSING and has no figures."""
    account = cfg["account"]
    export = ps.from_db(PrimexmExportRow.objects.filter(account=account))
    api = list(PrimexmRow.objects.filter(account=account).order_by("time", "seq"))
    api_days = {r.time.date() for r in api} | {t.date() for t in PrimexmPosition.objects.filter(account=account).values_list("time", flat=True)}
    export_days = {r["time"].date() for r in export}
    spans = [(i.first_day, i.last_day) for i in PrimexmImport.objects.filter(account=account)]
    active = export_days | api_days
    if not active:
        raise PrimexmError("neither an export nor PrimeXM has a row for this account yet")
    first_day, last_day = max(min(active), cfg["opening_day"]), max(active)

    def covered(d: date) -> bool:
        return d in export_days or any(a <= d <= b for a, b in spans)

    export_by_seq = {r["seq"]: r for r in export}
    # A day no export covers is built from PrimeXM's own wallet rows (the API), never guessed: each row's change is its balance minus the wallet's balance before it. Rows PrimeXM
    # hides (they share a millisecond with another row) are known only as a total, so they are counted by the wallet they belong to (type GAP), and the very latest ones from
    # PrimeXM's account balance. The day is marked "api_only" so nobody takes it for an export day.
    position_times = {p.seq: p.time for p in PrimexmPosition.objects.filter(account=account)}
    api_all, _info = ps.resolve(ps.from_db(api), position_times, live_balance)
    wanted = [r for r in api_all if not covered(r["time"].date()) and (r["type"] == "UNREAD" or r["seq"] not in export_by_seq)]
    # The change of a row is its balance minus the balance of its wallet at the row before it, taken from every row we hold (export or API), not from the API alone: a row the API
    # hides but the export has must not be counted twice. When PrimeXM names a different predecessor than the one we hold, rows lie between: the change is exact, the kind is the wallet's.
    fallback, last_bal, last_seq = [], {}, {}
    for r in sorted([x for x in export + wanted if x["type"] != "UNREAD"], key=lambda x: x["seq"]):
        if r["seq"] in export_by_seq and export_by_seq[r["seq"]] is r:
            last_bal[r["wallet"]], last_seq[r["wallet"]] = r["balance"], r["seq"]
            continue
        skipped = r["prev"] != last_seq.get(r["wallet"], -1)
        row = {**r, "amount": r["balance"] - last_bal.get(r["wallet"], Decimal("0")), "hidden_before": 1 if skipped else 0, "derived": skipped}
        fallback.append({**row, "type": "GAP"} if skipped else row)
        last_bal[r["wallet"]], last_seq[r["wallet"]] = r["balance"], r["seq"]
    fallback += [r for r in wanted if r["type"] == "UNREAD"]
    fallback_days = {r["time"].date() for r in fallback}
    rows_for_build = sorted(export + fallback, key=lambda r: (r["time"], r["seq"], 0 if r.get("derived") else 1))
    st = ps.build(rows_for_build, cfg["opening_day"], last_day, cfg["opening"], cfg["funded_through"], opening_title(cfg), tolerance=ps.TOLERANCE) if rows_for_build else None
    built = {d["date"]: d for d in st["days"]} if st else {}
    by_wallet: dict[str, list] = {}
    for r in api:
        by_wallet.setdefault(r.wallet, []).append(r)
    agree: dict = {}
    for r in api:                                  # every API row of a covered day must be the same row in the export (same sequence number, same balance)
        if covered(r.time.date()):
            e = export_by_seq.get(r.seq)
            ok_, n_ = agree.get(r.time.date(), (0, 0))
            agree[r.time.date()] = (ok_ + (1 if e is not None and abs(e["balance"] - r.balance) <= Decimal("0.01") else 0), n_ + 1)
    days, missing, mismatched, unconfirmed, api_only = [], [], [], [], []
    d = first_day
    while d <= last_day:
        b = built.get(d)
        if not covered(d) and d in api_days and b is not None:
            status = "api_only"
            api_only.append(d.isoformat())
        elif not covered(d) and d in api_days:
            status = "missing"
            missing.append(d.isoformat())
        elif not covered(d):
            status = "no_activity"
        else:
            status = "ok"
        row = dict(account=account, day=d, opening=0, pnl=0, commission=0, swap=0, compensation=0, deposits=0, withdrawals=0, in_opening=0, unread=0, other=0, closing=0, wallet_total=None,
                   reconciles=True, row_count=0, merged=0, note="", status=status, has_export=status != "missing", api_closing=None)
        if b:
            row.update(opening=b["opening"], pnl=b["pnl"], commission=b["commission"], swap=b["swap"], compensation=b["compensation"], deposits=b["deposit"], withdrawals=b["withdrawal"],
                       in_opening=b["deposit_in_opening"], unread=b["unread"], other=b["other"], closing=b["closing"], wallet_total=b["wallet_total"], row_count=len(b["rows"]))
        if status == "api_only":
            n_hidden = sum(1 for x in b["rows"] if x.get("hidden_before"))
            row["merged"] = n_hidden
            gap = b["wallet_gap"]
            live_off = d == last_day and live_balance is not None and abs(b["closing"] - live_balance) > ps.TOLERANCE
            if (gap is not None and gap > ps.TOLERANCE) or live_off:
                status = "mismatch"
                row["note"] = "from PrimeXM API rows; they do not add up to the balances PrimeXM reports"
            else:
                row["note"] = "from PrimeXM API rows, no export" + (f"; {n_hidden} row(s) PrimeXM hides are shown as a total" if n_hidden else "")
            row["has_export"] = False
            row["status"], row["reconciles"] = status, status != "mismatch"
            if status == "mismatch":
                mismatched.append(d.isoformat())
        if status == "ok" and b:
            api_c = live_balance if (d == last_day and live_balance is not None) else api_closing(account, d, by_wallet)
            row["api_closing"] = api_c
            earlier_missing = any(m < d.isoformat() for m in missing)
            good, seen = agree.get(d, (0, 0))
            if api_c is None:
                status = "api_unconfirmed"
                unconfirmed.append(d.isoformat())
                row["note"] = f"{good} of {seen} API rows agree with the export" if seen else "no API row this day"
            elif abs(b["closing"] - api_c) > ps.TOLERANCE:
                status = "after_missing" if earlier_missing else "mismatch"
                row["note"] = f"export closing {b['closing']:,.2f}, API {api_c:,.2f}"
            if seen and good < seen:
                status = "mismatch"
                row["note"] = f"{seen - good} of {seen} API rows are not the same in the export"
            if status == "ok" and b["wallet_gap"] is not None and b["wallet_gap"] > ps.TOLERANCE:
                status = "after_missing" if earlier_missing else "mismatch"       # the export's own balances do not add up to its own changes
            row["status"], row["reconciles"] = status, status not in ("mismatch",)
            if status == "mismatch":
                mismatched.append(d.isoformat())
        days.append(PrimexmDay(**row))
        d += timedelta(days=1)
    PrimexmDay.objects.filter(account=account).delete()
    PrimexmDay.objects.bulk_create(days)
    covered_days = [x for x in days if (x.has_export or x.day.isoformat() in api_only or x.day.isoformat() in mismatched and x.day in fallback_days) and x.status != "no_activity" and x.day in built]
    newest = covered_days[-1] if covered_days else None
    fetch.closing = newest.closing if newest else None
    if newest and newest.day == last_day and live_balance is not None:
        fetch.difference = newest.closing - live_balance
    fetch.reconciles = not mismatched and (fetch.difference is None or abs(fetch.difference) <= ps.TOLERANCE)
    notes = [f"EXPORT MISSING for {len(missing)} day(s): {', '.join(missing)}. Drop the PrimeXM wallet export in the inbox folder."] if missing else []
    if unconfirmed:
        notes.append(f"The API could not confirm the closing of {len(unconfirmed)} day(s) (rows PrimeXM hides lie around them): they are not marked OK.")
    if api_only:
        notes.append(f"No export covers {len(api_only)} day(s): {', '.join(api_only)}. They are built from PrimeXM's own wallet rows (marked 'from API rows'); drop the wallet export in the inbox to replace them with the exact split.")
    notes.append("The split of each day comes from the export files where there is one; the PrimeXM API checks the balance, and fills a day that has no export.")
    flags = ps.flags(st, notes) if st else notes + ["No export has been imported yet: no day has figures."]
    fetch.summary = {"opening": str(cfg["opening"]), "opening_day": cfg["opening_day"].isoformat(), "opening_title": opening_title(cfg), "funded_through": cfg["funded_through"].isoformat(),
                     "totals": {k: str(v) for k, v in st["totals"].items()} if st else {}, "flags": flags,
                     "gap": ({"from": st["gap"]["from"].isoformat(), "to": st["gap"]["to"].isoformat(), "text": st["gap"]["text"]} if st and st["gap"] else None),
                     "first_row": st["first_row"].isoformat() if st else "", "last_row": st["last_row"].isoformat() if st else "", "bad_days": mismatched, "missing_days": missing, "api_days": api_only,
                     "unconfirmed_days": unconfirmed, "export_rows": len(export), "imports": len(spans)}
    return st


def stale(account: str, now: datetime | None = None) -> bool:
    """True when the connection failed on three different days in a row (the fetches since the last good one)."""
    days = set()
    for f in PrimexmFetch.objects.filter(account=account).order_by("-started_at", "-id")[:40]:
        if f.ok:
            break
        days.add(f.started_at.date())
    return len(days) >= STALE_AFTER_DAYS
