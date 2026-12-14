"""manage.py check_bridge: sign in to the trade bridge once and save what it offers. Read only; see portal/bridge.py.

Writes logs/bridge-check.txt (no password, token or account figures) and, when the bridge gives its list of calls, logs/bridge-api.json.
"""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from portal.bridge import check, report_text


class Command(BaseCommand):
    help = "Check the connection to the trade bridge (reads only)."
    requires_system_checks = []

    def handle(self, *args, **options):
        result = check()
        text = report_text(result)
        folder = Path(settings.BASE_DIR) / "logs"
        folder.mkdir(exist_ok=True)
        (folder / "bridge-check.txt").write_text(text + "\n", encoding="utf-8")
        if result["spec"]:
            (folder / "bridge-api.json").write_text(json.dumps(result["spec"], indent=1), encoding="utf-8")
        self.stdout.write(text)
        self.stdout.write(f"\nSaved in {folder / 'bridge-check.txt'}")
