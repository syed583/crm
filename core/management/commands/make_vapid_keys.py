"""Makes the Web Push keys for call notifications and writes them to .env. Nothing is printed except what was done."""

import base64
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create CRM_VAPID_PUBLIC_KEY / CRM_VAPID_PRIVATE_KEY in .env (once). The private key is never shown."

    def handle(self, *args, **opts):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        env = Path(settings.BASE_DIR) / ".env"
        text = env.read_text(encoding="utf-8") if env.exists() else ""
        if any(line.strip().startswith(("CRM_VAPID_PUBLIC_KEY=", "CRM_VAPID_PRIVATE_KEY=")) and line.split("=", 1)[1].strip() for line in text.splitlines()):
            raise CommandError("Keys already exist in .env. Not changed (new keys would switch off every notification already turned on).")
        key = ec.generate_private_key(ec.SECP256R1())
        raw_private = key.private_numbers().private_value.to_bytes(32, "big")
        raw_public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
        lines = [line for line in text.splitlines() if not line.strip().startswith(("CRM_VAPID_PUBLIC_KEY=", "CRM_VAPID_PRIVATE_KEY="))]
        lines += ["", "# Web Push keys for call notifications (made by manage.py make_vapid_keys). Keep the private key secret.",
                  f"CRM_VAPID_PUBLIC_KEY={b64(raw_public)}", f"CRM_VAPID_PRIVATE_KEY={b64(raw_private)}"]
        env.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.stdout.write(self.style.SUCCESS("Keys written to .env. Restart the CRM service so it picks them up."))
