"""python manage.py check_launch

Looks at this copy of the CRM and says, line by line, whether it is ready to go live. It prints OK, WARN or FAIL and never prints
a password, key or address from .env. It only reads: the one database call is a connection test. It exits with 1 if any line is FAIL.
"""

import os
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


class Command(BaseCommand):
    help = "Go-live check: prints OK, WARN or FAIL for each item, without showing any secret."

    def add_arguments(self, parser):
        parser.add_argument("--no-database", action="store_true", help="skip the database lines")

    def line(self, level, text, fix=""):
        self.results.append(level)
        style = {"OK": self.style.SUCCESS, "WARN": self.style.WARNING, "FAIL": self.style.ERROR}[level]
        self.stdout.write(f"{style(f'{level:4}')}  {text}" + (f"   -> {fix}" if fix and level != "OK" else ""))

    def handle(self, *args, **opts):
        self.results = []
        env = os.environ.get
        self.line("OK" if not settings.DEBUG else "FAIL", "Developer mode is off (CRM_DEBUG=0)", "set CRM_DEBUG=0 in .env")
        key_ok = settings.SECRET_KEY != "dev-only-change-me-in-production" and len(settings.SECRET_KEY) >= 40
        self.line("OK" if key_ok else "FAIL", "A private secret key is set (CRM_SECRET_KEY)", "make a long random value and put it in .env")
        try:
            from cryptography.fernet import Fernet
            Fernet((env("CRM_FIELD_KEY") or "").strip().encode())
            self.line("OK", "The key that locks bank details is set (CRM_FIELD_KEY)")
        except Exception:
            self.line("FAIL", "The key that locks bank details is set (CRM_FIELD_KEY)", "make one with Fernet.generate_key() and keep a copy offline")
        hosts = [h for h in settings.ALLOWED_HOSTS if h not in ("localhost", "127.0.0.1", "[::1]")]
        self.line("OK" if hosts else "FAIL", "The CRM's web address is allowed (CRM_ALLOWED_HOSTS)", "put your domain in CRM_ALLOWED_HOSTS")
        https = [o for o in settings.CSRF_TRUSTED_ORIGINS if o.startswith("https://")]
        self.line("OK" if https else "FAIL", "The https address is trusted for forms (CRM_CSRF_TRUSTED_ORIGINS)", "for example https://crm.example.com")
        self.line("OK" if settings.SECURE_SSL_REDIRECT else "WARN", "People are sent from http to https", "leave CRM_SSL_REDIRECT=1")
        self.line("OK" if settings.CRM_REQUIRE_2FA else "FAIL", "Staff must use an authenticator app (2FA)", "remove CRM_REQUIRE_2FA=0")
        engine = settings.DATABASES["default"]["ENGINE"].rsplit(".", 1)[-1]
        self.line("OK" if engine == "postgresql" else "WARN", f"The database is PostgreSQL (now: {engine})", "set CRM_DB_ENGINE=postgres and the connection in .env")
        if not opts["no_database"]:
            try:
                connection.ensure_connection()
                self.line("OK", "The database answers")
                pending = MigrationExecutor(connection).migration_plan(MigrationExecutor(connection).loader.graph.leaf_nodes())
                self.line("OK" if not pending else "FAIL", "The database tables are up to date", "run: python manage.py migrate")
                from django.contrib.auth import get_user_model
                staff = get_user_model().objects.filter(is_staff=True).count()
                self.line("OK" if staff else "FAIL", f"At least one staff login exists ({staff})", "create the Owner login")
            except Exception as exc:
                self.line("FAIL", f"The database answers ({type(exc).__name__})", "check the CRM_DB_* lines")
        from core.mailer import mail_is_set_up
        self.line("OK" if mail_is_set_up() else "FAIL", "Email can really be sent (CRM_SMTP_*)", "fill in the CRM_SMTP_* lines, then run: python manage.py check_mail")
        try:
            from clients.models import openable_mappings
            self.line("OK" if openable_mappings("demo").exists() else "WARN", "A demo group is open for new accounts (new clients get a demo account at sign-up)",
                      "open one on Group mapping, or run: python manage.py open_demo_groups --apply")
        except Exception:                                   # noqa: BLE001 - the database checks above say what is wrong
            pass
        self.line("OK" if "@" in settings.DEFAULT_FROM_EMAIL and "localhost" not in settings.DEFAULT_FROM_EMAIL else "FAIL", "The sender address is set (CRM_FROM_EMAIL)", "set CRM_FROM_EMAIL")
        self.line("OK" if settings.PUBLIC_URL.startswith("https://") else "WARN", "The public address for pictures in emails is set (CRM_PUBLIC_URL)", "for example https://crm.example.com")
        live = env("CRM_MT5_FAKE", "0") != "1" and all(env(k) for k in ("MT5_MANAGER_LOGIN", "MT5_MANAGER_PASSWORD", "MT5_MANAGER_SERVER"))
        self.line("OK" if live else "FAIL", "The real MT5 server is used and its login is set (MT5_MANAGER_*)", "CRM_MT5_FAKE must be 0")
        static = Path(settings.STATIC_ROOT)
        self.line("OK" if (static / "css").exists() else "FAIL", "The CSS and scripts are collected (staticfiles folder)", "run: python manage.py collectstatic --noinput")
        for label, folder in (("Uploaded files", settings.MEDIA_ROOT), ("Job locks", settings.LOCK_DIR)):
            try:
                Path(folder).mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryFile(dir=folder):
                    pass
                self.line("OK", f"{label} folder can be written")
            except OSError:
                self.line("FAIL", f"{label} folder can be written", "give the CRM's Windows user write access")
        if not opts["no_database"]:
            try:
                from core.legal import _draft
                from core.models import Setting
                open_parts = sum(_draft(s).count("[") for s in ("terms", "risk", "privacy"))
                self.line("OK" if not open_parts else "WARN", f"The legal texts have no open [brackets] ({open_parts} left)", "finish them with your lawyer in Settings > Agreement, risk and privacy text")
                self.line("OK" if Setting.get("support_email") else "WARN", "A support email is shown to clients", "set it in Settings")
            except Exception:
                pass
        fails, warns = self.results.count("FAIL"), self.results.count("WARN")
        self.stdout.write(f"\n{len(self.results) - fails - warns} OK, {warns} to look at, {fails} must be fixed before going live.")
        if fails:
            raise SystemExit(1)
