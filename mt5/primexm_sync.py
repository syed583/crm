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
from mt5.models import PrimexmDay, PrimexmFetch, PrimexmPosition, PrimexmRow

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


def run(kind: str = PrimexmFetch.MANUAL, reader=None, now: datetime | None = None, environ=None) -> PrimexmFetch:
    """One fetch. On a failure the data already stored stays exactly as it was and the failure is written to the log and to the fetch row. Running it twice gives the same data."""
    given = now
    now = now or datetime.now(timezone.utc)
    cfg, problem = configured(environ)
    fetch = PrimexmFetch(account=(cfg or {}).get("account", ""), kind=kind, started_at=now)
    try:
        if not cfg:
            raise PrimexmError(problem)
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
    fetch.finished_at = datetime.now(timezone.utc) if given is None else now
    fetch.save()
    return fetch


def rebuild(fetch: PrimexmFetch, cfg: dict, now: datetime, live_balance: Decimal | None) -> dict:
    """The daily statement from the stored rows, written to the database (every day, replacing the old days). The same `build` as the command that reads an export."""
    account = cfg["account"]
    stored = ps.from_db(PrimexmRow.objects.filter(account=account))
    if not stored:
        raise PrimexmError("PrimeXM returned no wallet rows for this account")
    positions = dict(PrimexmPosition.objects.filter(account=account).values_list("seq", "time"))
    rows, info = ps.resolve(stored, positions, live_balance)
    st = ps.build(rows, cfg["opening_day"], rows[-1]["time"].date(), cfg["opening"], cfg["funded_through"], opening_title(cfg), tolerance=ps.TOLERANCE)
    notes = []
    if info["hidden_rows"]:
        notes.append(f"{info['hidden_rows']} wallet rows are not given by PrimeXM one by one (they share a millisecond with a later row). {info['merged_rows']} stored rows carry the change of the hidden rows"
                     " before them too: totals and balances are exact, the split between days and symbols is not.")
    if info["live_difference"] is not None and info["tail_explained"] is False:
        notes.append(f"PrimeXM's account balance differs from the wallets read by {info['live_difference']:,.2f} and no missing row explains it.")
    days = []
    for d in st["days"]:
        ok = d["wallet_gap"] is None or d["wallet_gap"] <= ps.TOLERANCE
        days.append(PrimexmDay(account=account, day=d["date"], opening=d["opening"], pnl=d["pnl"], commission=d["commission"], swap=d["swap"], compensation=d["compensation"],
                               deposits=d["deposit"], in_opening=d["deposit_in_opening"], unread=d["unread"], other=d["other"], closing=d["closing"], wallet_total=d["wallet_total"],
                               reconciles=ok, row_count=len(d["rows"]), merged=sum(1 for r in d["rows"] if r.get("derived"))))
    PrimexmDay.objects.filter(account=account).delete()
    PrimexmDay.objects.bulk_create(days)
    fetch.closing = st["closing"]
    if live_balance is not None:
        fetch.difference = st["closing"] - live_balance
    bad_days = [d.day.isoformat() for d in days if not d.reconciles]
    fetch.reconciles = (not bad_days) and (live_balance is None or abs(fetch.difference) <= ps.TOLERANCE) and info["tail_explained"] is not False
    fetch.summary = {"opening": str(cfg["opening"]), "opening_day": cfg["opening_day"].isoformat(), "opening_title": opening_title(cfg), "funded_through": cfg["funded_through"].isoformat(),
                     "totals": {k: str(v) for k, v in st["totals"].items()}, "flags": ps.flags(st, notes), "gap": ({"from": st["gap"]["from"].isoformat(), "to": st["gap"]["to"].isoformat(),
                     "text": st["gap"]["text"]} if st["gap"] else None), "first_row": st["first_row"].isoformat(), "last_row": st["last_row"].isoformat(), "hidden_rows": info["hidden_rows"],
                     "unread_tail": str(info["tail"]), "merged_rows": info["merged_rows"], "bad_days": bad_days, "live_difference": None if info["live_difference"] is None else str(info["live_difference"]),
                     "rows": st["rows"]}
    return st


def stale(account: str, now: datetime | None = None) -> bool:
    """True when the connection failed on three different days in a row (the fetches since the last good one)."""
    days = set()
    for f in PrimexmFetch.objects.filter(account=account).order_by("-started_at", "-id")[:40]:
        if f.ok:
            break
        days.add(f.started_at.date())
    return len(days) >= STALE_AFTER_DAYS
