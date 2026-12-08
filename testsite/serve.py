"""A copy of the CRM that is safe to let other people try.

Pretend MT5, its own database holding only the account types and branding, no email, and nothing read from .env
except one thing: TELEGRAM_TEST_BOT_TOKEN, a bot kept only for testers (never one of the real bots). It listens on this machine only; a tunnel is what makes it reachable from outside.

    .venv\\Scripts\\python testsite\\serve.py
"""

import json
import os
import pickle
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
DATA = HERE / "data"          # not in git: the test database, uploads, keys and the test admin's login
PORT = 8767


def keep_real_secrets_out() -> None:
    """Every place that reads .env gets nothing, and no inherited setting leaks in."""
    global read_env_file
    import dotenv
    read_env_file = dotenv.dotenv_values
    dotenv.load_dotenv = lambda *a, **k: False
    dotenv.dotenv_values = lambda *a, **k: {}
    for name in list(os.environ):
        if re.match(r"(CRM_|MT5_|TP_|TELEGRAM_|PXM_|PRIMEXM_|PAYMENT_|LP\d)", name):
            del os.environ[name]


def test_bot_token() -> str:
    """The testers' bot, read each time so adding it needs no restart. A real bot's token is refused:
    reading its messages from here would take them away from the real CRM."""
    values = {k: (v or "").strip() for k, v in read_env_file(PROJECT / ".env").items()}
    token = values.get("TELEGRAM_TEST_BOT_TOKEN", "")
    real = {values.get("TELEGRAM_BOT_TOKEN"), values.get("TELEGRAM_CLIENT_BOT_TOKEN")}
    return "" if token in real else token


def send_telegram_alerts() -> None:
    from django.db import close_old_connections

    from core import telegram
    while True:
        try:
            telegram.tick()
        except Exception as exc:
            print("telegram alerts failed:", type(exc).__name__)
        finally:
            close_old_connections()
        time.sleep(10)


def configure() -> None:
    from cryptography.fernet import Fernet
    DATA.mkdir(exist_ok=True)
    keys_file = DATA / "keys.json"
    if not keys_file.exists():
        keys_file.write_text(json.dumps({"secret": secrets.token_urlsafe(50), "field": Fernet.generate_key().decode()}), encoding="utf-8")
    keys = json.loads(keys_file.read_text(encoding="utf-8"))
    os.environ.update({
        "CRM_SECRET_KEY": keys["secret"], "CRM_FIELD_KEY": keys["field"], "CRM_DEBUG": "0", "CRM_SSL_REDIRECT": "0",
        "CRM_MT5_FAKE": "1", "CRM_OCR_ENABLED": "0", "CRM_ALLOWED_HOSTS": ".trycloudflare.com,localhost,127.0.0.1",
        "CRM_MT5_SERVER_NAME": "TEST SERVER (pretend)", "DJANGO_SETTINGS_MODULE": "crm.settings",
    })
    sys.path.insert(0, str(PROJECT))
    os.chdir(PROJECT)
    import crm.settings as conf
    conf.DATABASES["default"]["NAME"] = DATA / "db.sqlite3"
    conf.MEDIA_ROOT = DATA / "media"
    conf.COPIER_LOCK = DATA / ".copier.lock"
    conf.LOCK_DIR = DATA / "locks"
    conf.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    import django
    django.setup()
    from core import telegram
    telegram.token = lambda bot="admin": test_bot_token() if bot == "client" else ""      # testers only, no staff bot


def first_run() -> None:
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.core.management import call_command

    from core.models import Setting, ensure_roles
    call_command("migrate", verbosity=0)
    ensure_roles()
    users = get_user_model().objects
    if users.filter(username="testadmin").exists():
        return
    if (DATA / "config.json").exists():
        call_command("loaddata", str(DATA / "config.json"), verbosity=0)
    if (DATA / "branding.json").exists():          # company name, colour, logo, support email
        for key, value in json.loads((DATA / "branding.json").read_text(encoding="utf-8")).items():
            Setting.set(key, value)
    password = secrets.token_urlsafe(12)
    admin = users.create_user("testadmin", password=password, is_staff=True, first_name="Test", last_name="Admin")
    admin.groups.add(Group.objects.get(name="Owner"))
    (DATA / "LOGIN.txt").write_text(f"Test site admin\nUser name: testadmin\nPassword: {password}\n", encoding="utf-8")


def real_address(app):
    """Behind the tunnel every visitor would look like this machine; take the address the tunnel reports."""
    def wrapped(environ, start_response):
        if environ.get("HTTP_CF_CONNECTING_IP"):
            environ["REMOTE_ADDR"] = environ["HTTP_CF_CONNECTING_IP"]
        return app(environ, start_response)
    return wrapped


def keep_pretend_accounts(app):
    """The pretend MT5 lives in memory: save it after every change, so a restart does not lose testers' accounts."""
    from mt5 import manager_service as mt5
    saved, lock = DATA / "pretend_mt5.pickle", threading.Lock()
    parts = (mt5._FAKE_ACCOUNTS, mt5._FAKE_POSITIONS, mt5._FAKE_NEXT_LOGIN, mt5._FAKE_NEXT_DEAL)
    if saved.exists():
        for target, value in zip(parts, pickle.loads(saved.read_bytes())):      # our own file, in our own data folder
            if isinstance(target, dict):
                target.update(value)
            else:
                target[:] = value

    def wrapped(environ, start_response):
        response = app(environ, start_response)
        if environ.get("REQUEST_METHOD") == "POST":
            with lock:
                saved.write_bytes(pickle.dumps(parts))
        return response
    return wrapped


class Threaded(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def main() -> None:
    keep_real_secrets_out()
    configure()
    first_run()
    threading.Thread(target=send_telegram_alerts, daemon=True).start()
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application
    print(f"Test site on http://localhost:{PORT} (pretend MT5). Admin login is in testsite/data/LOGIN.txt")
    make_server("127.0.0.1", PORT, real_address(keep_pretend_accounts(StaticFilesHandler(get_wsgi_application()))), server_class=Threaded).serve_forever()


if __name__ == "__main__":
    main()
