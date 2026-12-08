"""Runs the automatic work (run_jobs) inside the development server, so nothing extra has to be started.

The interval is the owner's setting auto_jobs_minutes (0 = off). A production server runs
``manage.py run_jobs --every 300`` as its own service instead.
"""

from __future__ import annotations

import io
import logging
import os
import sys
import threading
import time

from django.core.management import call_command
from django.db import close_old_connections

logger = logging.getLogger(__name__)


def run_if_due(now: float | None = None) -> bool:
    from .models import Setting
    from .parsing import safe_int
    minutes = safe_int(Setting.get("auto_jobs_minutes"), 5, 0)
    if not minutes:
        return False
    now = time.time() if now is None else now
    if now - safe_int(Setting.get("jobs_started_at"), 0, 0) < minutes * 60:
        return False     # also when a separate run_jobs window did the work a moment ago
    call_command("run_jobs", stdout=io.StringIO(), stderr=io.StringIO())
    return True


def _loop() -> None:
    time.sleep(60)       # let the server finish starting
    from . import telegram
    while True:
        try:
            run_if_due()
        except Exception:
            logger.exception("automatic work failed")
        try:
            telegram.tick()
        except Exception:
            logger.exception("telegram alerts failed")
        finally:
            close_old_connections()
        time.sleep(30)


def start_with_server() -> None:
    if "runserver" not in sys.argv or (os.environ.get("RUN_MAIN") != "true" and "--noreload" not in sys.argv):
        return
    threading.Thread(target=_loop, name="crm-jobs", daemon=True).start()
