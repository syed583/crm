"""Write the two step-1 outputs: mt5_groups_verified.json and STEP1_RESULT.md.

Both files are written on every run, whether it succeeded or not, so they
always describe the most recent attempt truthfully. No credentials, server
addresses or client personal data are written.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .probe import READ_ONLY_METHODS, ProbeResult
from .sdk import SdkInfo

JSON_NAME = "mt5_groups_verified.json"
MD_NAME = "STEP1_RESULT.md"


def write_outputs(
    out_dir: Path,
    sdk: SdkInfo,
    result: ProbeResult | None,
    failure: str | None,
    missing_env: list[str],
    run_at: str,
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / JSON_NAME
    md_path = out_dir / MD_NAME
    json_path.write_text(_json_text(sdk, result, failure, missing_env, run_at), encoding="utf-8")
    md_path.write_text(_markdown_text(sdk, result, failure, missing_env, run_at), encoding="utf-8")
    return json_path, md_path


def _json_text(sdk, result, failure, missing_env, run_at) -> str:
    verified = bool(result and result.verified)
    payload = {
        "verified": verified,
        "run_at_utc": run_at,
        "probe_version": __version__,
        "sdk": {
            "pip_package": sdk.pip_name,
            "import_name": sdk.import_name,
            "available": sdk.available,
            "version": sdk.version,
            "python": sdk.python,
            "os": sdk.os_name,
        },
        "missing_environment_variables": missing_env,
        "failure": failure,
        "read_only_methods_used": list(READ_ONLY_METHODS),
        "server_time": result.server_time if result else None,
        "server_name": result.network_server if result else None,
        "group_count": len(result.groups) if result else 0,
        "total_accounts": result.total_accounts if result else 0,
        "groups": [asdict(g) for g in result.groups] if result else [],
        "field_names_returned_by_server": result.field_names if result else {},
        "notes": result.notes if result else [],
    }
    return json.dumps(payload, indent=2, ensure_ascii=True) + "\n"


def _markdown_text(sdk, result, failure, missing_env, run_at) -> str:
    verified = bool(result and result.verified)
    lines: list[str] = []
    lines.append("# Step 1 result: MT5 Manager API connection")
    lines.append("")
    lines.append("This file is written by `python -m mt5_probe` on every run. Do not edit by hand.")
    lines.append("")
    lines.append(f"- Last run (UTC): {run_at}")
    lines.append(f"- Status: **{'VERIFIED' if verified else 'NOT VERIFIED'}**")
    lines.append(f"- Probe version: {__version__}")
    lines.append("")
    lines.append("## Integration route")
    lines.append("")
    lines.append(
        "The probe uses the official MetaQuotes **MT5 Manager API for Python** "
        f"(pip package `{sdk.pip_name}`, imports as `{sdk.import_name}`). It ships the "
        "MetaQuotes `MT5APIManager64.dll`, so no separate C++ or .NET SDK is needed. "
        "It is Windows only and needs a *manager* login on the broker's MT5 server. "
        "The `MetaTrader5` pip package is a different thing: it drives a desktop "
        "terminal with a *client* login and cannot list groups or other accounts."
    )
    lines.append("")
    lines.append("## Environment on the build machine")
    lines.append("")
    lines.append(f"- Python: {sdk.python} on {sdk.os_name}")
    if sdk.available:
        lines.append(f"- `{sdk.pip_name}`: installed, version {sdk.version or 'unknown'}")
    else:
        lines.append(f"- `{sdk.pip_name}`: **not available**. {sdk.error}")
    if missing_env:
        lines.append("- Environment variables: **missing** " + ", ".join(f"`{m}`" for m in missing_env))
    else:
        lines.append("- Environment variables: all required variables set (values not recorded here)")
    lines.append("")

    if not verified:
        lines.append("## What happened")
        lines.append("")
        lines.append("The connection to an MT5 server has **not yet been verified**.")
        lines.append("")
        if failure:
            lines.append("Reason:")
            lines.append("")
            lines.append("```")
            lines.append(failure.strip())
            lines.append("```")
            lines.append("")
        lines.append("## What is still needed")
        lines.append("")
        if not sdk.available:
            lines.append(f"- Install the SDK: `pip install {sdk.pip_name}` (Windows, 64-bit Python).")
        if missing_env:
            lines.append("- From the MT5 hosting provider: the server address (host:port), a **manager** login and its password, with read rights to the client groups.")
            lines.append("- Put them in `.env` (copy `.env.example`) or set them in the shell. Never in chat, documents or git.")
        if sdk.available and not missing_env:
            lines.append("- Fix the connection problem above (network reach, address, manager rights) and run the probe again.")
        lines.append("- Run `python -m mt5_probe` again. When it passes, this file and `mt5_groups_verified.json` are rewritten with the real group list.")
        lines.append("")
        lines.append("Until this says VERIFIED, do not start account creation, KYC or the client view (PRD section 11).")
        lines.append("")
        return "\n".join(lines)

    assert result is not None
    lines.append("## What the server returned")
    lines.append("")
    lines.append(f"- Server time: {result.server_time or 'n/a'}")
    lines.append(f"- Groups: {len(result.groups)}")
    lines.append(f"- Accounts (all groups): {result.total_accounts}")
    lines.append("")
    lines.append("| Group | Currency | Accounts | Sampled | Balance total | Equity total | Open positions |")
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    for g in result.groups:
        lines.append(
            f"| `{g.name}` | {g.currency or ''} | {g.account_count} | {g.accounts_sampled} | "
            f"{g.balance_total:,.2f} | {g.equity_total:,.2f} | {g.open_positions} |"
        )
    lines.append("")
    lines.append("Balance and equity totals cover the sampled accounts only "
                 "(`MT5_PROBE_MAX_ACCOUNTS_PER_GROUP`, default 50).")
    lines.append("")
    non_usd = [g.name for g in result.groups if g.currency and g.currency.upper() != "USD"]
    if non_usd:
        lines.append("**Check against PRD 5C (accounts are always USD):** these groups are not USD: "
                     + ", ".join(f"`{n}`" for n in non_usd))
        lines.append("")
    lines.append("## Field names returned by the server")
    lines.append("")
    for kind, names in result.field_names.items():
        lines.append(f"- **{kind}** ({len(names)}): " + ", ".join(f"`{n}`" for n in names))
    lines.append("")
    lines.append("## Read-only guarantee")
    lines.append("")
    lines.append("Only these Manager API methods were called: " + ", ".join(f"`{m}`" for m in READ_ONLY_METHODS) + ".")
    lines.append("No create, update or delete method was used.")
    lines.append("")
    if result.notes:
        lines.append("## Notes")
        lines.append("")
        for n in result.notes:
            lines.append(f"- {n}")
        lines.append("")
    lines.append("## Next step")
    lines.append("")
    lines.append("The group list in `mt5_groups_verified.json` now drives the group mapping in PRD section 5B. "
                 "Build step 1 has passed; account creation, KYC and the client view can start.")
    lines.append("")
    return "\n".join(lines)
