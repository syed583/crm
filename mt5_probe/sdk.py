"""Locate the MetaQuotes Manager API for Python (the ``mt5manager`` package).

Why this route
--------------
MetaQuotes publishes the MT5 Manager API for Python on PyPI under the name
``mt5manager``. The package imports as ``MT5Manager`` and ships the official
``MT5APIManager64.dll``, so no separate C++/.NET SDK download is needed. It is
Windows only and needs a *manager* login on the broker's MT5 server. This is
not the ``MetaTrader5`` pip package, which talks to a desktop terminal with a
*client* login and cannot list groups or other people's accounts.
"""

from __future__ import annotations

import importlib
import platform
import sys
from dataclasses import dataclass

PIP_NAME = "mt5manager"
IMPORT_NAME = "MT5Manager"


@dataclass
class SdkInfo:
    available: bool
    import_name: str = IMPORT_NAME
    pip_name: str = PIP_NAME
    version: str | None = None
    location: str | None = None
    python: str = sys.version.split()[0]
    os_name: str = f"{platform.system()} {platform.release()}"
    error: str | None = None
    module: object | None = None


def load_sdk() -> SdkInfo:
    """Import MT5Manager and report what was found. Never raises."""
    if platform.system() != "Windows":
        return SdkInfo(
            available=False,
            error=f"{PIP_NAME} is Windows only; this machine runs {platform.system()}.",
        )
    try:
        module = importlib.import_module(IMPORT_NAME)
    except ImportError as exc:
        return SdkInfo(
            available=False,
            error=(
                f"Python package '{PIP_NAME}' is not installed for "
                f"{sys.executable}. Install it with: pip install {PIP_NAME}  "
                f"(import error: {exc})"
            ),
        )
    except OSError as exc:  # DLL present but failed to load
        return SdkInfo(available=False, error=f"{IMPORT_NAME} failed to load its DLL: {exc}")

    version = None
    try:
        from importlib.metadata import version as _pkg_version

        version = _pkg_version(PIP_NAME)
    except Exception:  # metadata missing; the import still worked
        version = None

    return SdkInfo(
        available=True,
        version=version,
        location=getattr(module, "__file__", None),
        module=module,
    )
