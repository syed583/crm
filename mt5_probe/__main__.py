"""Command line entry: ``python -m mt5_probe``.

Exit codes
  0  connected and the group list was written (VERIFIED)
  2  required environment variables are missing
  3  the mt5manager SDK is not installed or will not load
  4  could not connect to the MT5 server
  5  connected but the read failed
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import __version__
from .config import load_config, load_dotenv_if_present, missing_variables
from .probe import ProbeError, run_probe
from .report import write_outputs
from .sdk import load_sdk


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mt5_probe",
        description="Read-only MT5 Manager API connection test (Forex CRM build step 1).",
    )
    parser.add_argument("--out-dir", type=Path, default=None,
                        help="where to write mt5_groups_verified.json and STEP1_RESULT.md (default: docs, or MT5_PROBE_OUTPUT_DIR)")
    parser.add_argument("--no-write", action="store_true", help="do not write the output files")
    parser.add_argument("--version", action="version", version=f"mt5_probe {__version__}")
    args = parser.parse_args(argv)

    run_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"mt5_probe {__version__}  (read-only MT5 Manager API test)")

    if load_dotenv_if_present():
        print("Loaded settings from .env")

    sdk = load_sdk()
    if sdk.available:
        print(f"SDK: {sdk.pip_name} {sdk.version or ''} found at {sdk.location}")
    else:
        print(f"SDK: NOT AVAILABLE. {sdk.error}")

    missing = missing_variables()
    config = None
    failure = None
    result = None
    code = 0

    if missing:
        failure = ("Missing environment variable(s): " + ", ".join(missing) + ".\n"
                   "Copy .env.example to .env and fill in the values from your MT5 hosting provider. "
                   "(MT5_MANAGER_HOST plus MT5_MANAGER_PORT can replace MT5_MANAGER_SERVER.)")
        code = 2
    elif not sdk.available:
        failure = sdk.error
        code = 3
    else:
        try:
            config = load_config()
        except ValueError as exc:
            failure, code = str(exc), 2

    if config is not None and code == 0:
        try:
            result = run_probe(config, sdk.module, log=print)
        except ProbeError as exc:
            failure, code = str(exc), exc.code
        except KeyboardInterrupt:
            failure, code = "Interrupted by user.", 130

    out_dir = args.out_dir or (config.output_dir if config else Path("docs"))
    if not args.no_write:
        json_path, md_path = write_outputs(out_dir, sdk, result, failure, missing, run_at)
        print(f"Wrote {json_path} and {md_path}")

    if code == 0 and result is not None:
        print(f"VERIFIED: {len(result.groups)} group(s), {result.total_accounts} account(s).")
    else:
        print("")
        print("NOT VERIFIED.")
        print(failure or "Unknown failure.")
    return code


if __name__ == "__main__":
    sys.exit(main())
