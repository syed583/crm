"""Read probe settings from environment variables.

Credentials are never typed in chat, written to documents or committed.
They come only from the environment (or a local ``.env`` file that git
ignores). This module never prints or logs the password.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Required
ENV_SERVER = "MT5_MANAGER_SERVER"      # host:port of the MT5 server, e.g. mt5.example.com:443
ENV_LOGIN = "MT5_MANAGER_LOGIN"        # manager (not client) login number
ENV_PASSWORD = "MT5_MANAGER_PASSWORD"  # manager password

# Optional
ENV_TIMEOUT_MS = "MT5_MANAGER_TIMEOUT_MS"              # default 30000
ENV_MAX_ACCOUNTS = "MT5_PROBE_MAX_ACCOUNTS_PER_GROUP"  # default 50
ENV_OUT_DIR = "MT5_PROBE_OUTPUT_DIR"                   # default docs

REQUIRED = (ENV_SERVER, ENV_LOGIN, ENV_PASSWORD)


@dataclass
class ProbeConfig:
    server: str
    login: int
    password: str = field(repr=False)
    timeout_ms: int = 30_000
    max_accounts_per_group: int = 50
    output_dir: Path = Path("docs")

    def __repr__(self) -> str:  # never leak the password through repr/logging
        return (
            f"ProbeConfig(server={self.server!r}, login={self.login}, "
            f"password=<hidden>, timeout_ms={self.timeout_ms}, "
            f"max_accounts_per_group={self.max_accounts_per_group}, "
            f"output_dir={str(self.output_dir)!r})"
        )


def load_dotenv_if_present(cwd: Path | None = None) -> bool:
    """Load a local .env file into os.environ if python-dotenv is installed.

    Returns True if a .env file was found and loaded. Values already set in
    the real environment win over the file.
    """
    path = (cwd or Path.cwd()) / ".env"
    if not path.is_file():
        return False
    try:
        from dotenv import load_dotenv  # type: ignore
    except ImportError:
        return False
    load_dotenv(path, override=False)
    return True


def missing_variables(env: dict[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    return [name for name in REQUIRED if not (env.get(name) or "").strip()]


def load_config(env: dict[str, str] | None = None) -> ProbeConfig:
    """Build a ProbeConfig from the environment.

    Raises ValueError with a readable message listing exactly which
    variables are missing or malformed. The message never contains values.
    """
    env = os.environ if env is None else env
    missing = missing_variables(env)
    if missing:
        raise ValueError(
            "Missing environment variable(s): " + ", ".join(missing) + ".\n"
            "Copy .env.example to .env and fill in the values from your MT5 "
            "hosting provider, or set them in the shell before running."
        )

    login_raw = env[ENV_LOGIN].strip()
    if not login_raw.isdigit():
        raise ValueError(f"{ENV_LOGIN} must be a whole number (the manager login).")

    def _int(name: str, default: int) -> int:
        raw = (env.get(name) or "").strip()
        if not raw:
            return default
        if not raw.isdigit():
            raise ValueError(f"{name} must be a whole number if set.")
        return int(raw)

    return ProbeConfig(
        server=env[ENV_SERVER].strip(),
        login=int(login_raw),
        password=env[ENV_PASSWORD],
        timeout_ms=_int(ENV_TIMEOUT_MS, 30_000),
        max_accounts_per_group=_int(ENV_MAX_ACCOUNTS, 50),
        output_dir=Path((env.get(ENV_OUT_DIR) or "docs").strip()),
    )
