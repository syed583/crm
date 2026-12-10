"""Load the MT5 group list into the database.

Two sources:
- the verified JSON written by the step-1 probe (docs/mt5_groups_verified.json)
- live from the Manager API, by running the step-1 probe in-process (read-only)

Both go through ``import_groups`` so the result shape is identical.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from django.db import transaction
from django.utils import timezone

from .models import GroupMapping, ImportRun, MT5Group


class ImportError_(Exception):
    pass


def load_verified_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ImportError_(f"{path} does not exist. Run the step-1 probe first: py -3.14 -m mt5_probe")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("verified"):
        raise ImportError_(
            f"{path.name} says the connection is NOT verified "
            f"(reason: {data.get('failure') or 'unknown'}). Nothing imported."
        )
    return data


def fetch_live(write_docs: bool = True) -> dict[str, Any]:
    """Run the read-only probe against the live server using env credentials. write_docs=False leaves the docs folder alone."""
    from mt5_probe.config import load_config
    from mt5_probe.probe import ProbeError, run_probe
    from mt5_probe.report import write_outputs
    from mt5_probe.sdk import load_sdk
    from django.conf import settings

    sdk = load_sdk()
    if not sdk.available:
        raise ImportError_(sdk.error or "MT5 Manager SDK not available")
    try:
        config = load_config()
    except ValueError as exc:
        raise ImportError_(str(exc)) from exc
    try:
        result = run_probe(config, sdk.module, log=lambda s: None)
    except ProbeError as exc:
        raise ImportError_(str(exc)) from exc
    # keep the docs in step with what the CRM imported
    if write_docs:
        out_dir = Path(settings.MT5_GROUPS_JSON).parent
        write_outputs(out_dir, sdk, result, None, [], timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"))
    return {
        "verified": True,
        "groups": [asdict(g) for g in result.groups],
        "total_accounts": result.total_accounts,
        "server_name": result.network_server or "",
    }


@transaction.atomic
def import_groups(data: dict[str, Any], source: str, user=None) -> ImportRun:
    run = ImportRun(source=source, ran_by=user)
    seen: set[str] = set()
    new_groups = 0
    for g in data.get("groups", []):
        name = g["name"]
        seen.add(name)
        group, created = MT5Group.objects.update_or_create(
            name=name,
            defaults={
                "currency": g.get("currency") or "",
                "company": g.get("company") or "",
                "demo_leverage": g.get("demo_leverage"),
                "margin_call": g.get("margin_call"),
                "margin_stop_out": g.get("margin_stop_out"),
                "permissions_flags": g.get("permissions_flags"),
                "account_count": g.get("account_count") or 0,
                "open_positions": g.get("open_positions") or 0,
                "balance_total": g.get("balance_total") or 0.0,
                "equity_total": g.get("equity_total") or 0.0,
                "present_in_last_import": True,
            },
        )
        if created:
            new_groups += 1
            GroupMapping.objects.create(
                group=group,
                kind=GroupMapping.suggest_kind(name),
                book=GroupMapping.suggest_book(name),
            )
        else:
            GroupMapping.objects.get_or_create(group=group)
    # groups that disappeared from the server stay in the DB (mappings and history) but are flagged
    MT5Group.objects.exclude(name__in=seen).update(present_in_last_import=False)

    run.ok = True
    run.group_count = len(seen)
    run.account_count = int(data.get("total_accounts") or 0)
    run.new_groups = new_groups
    run.server_name = (data.get("server_name") or "")[:120]
    run.message = f"Imported {len(seen)} groups ({new_groups} new), {run.account_count} accounts."
    run.save()
    return run


def record_failure(source: str, message: str, user=None) -> ImportRun:
    return ImportRun.objects.create(source=source, ok=False, message=message, ran_by=user)
