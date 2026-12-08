"""One at a time. Two identical requests arriving together must not both move money."""

from __future__ import annotations

import time
from contextlib import contextmanager

from django.conf import settings

from .scheduler import take_lock

BUSY = "This is already being processed. Please wait a moment and check before trying again."


@contextmanager
def only_one(name: str, wait: float = 20):
    """Hold `name` across every thread and server process on this machine, or refuse."""
    from clients.services import AccountRuleError
    settings.LOCK_DIR.mkdir(exist_ok=True)
    deadline = time.monotonic() + wait
    while (handle := take_lock(settings.LOCK_DIR / f"{name}.lock")) is None:
        if time.monotonic() > deadline:
            raise AccountRuleError(BUSY)
        time.sleep(0.05)
    try:
        yield
    finally:
        handle.close()
