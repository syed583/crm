"""Telegram alerts.

A Telegram bot cannot write to a phone number: each person presses Start in the bot once, from a Connect link in the CRM.
Clients are then told when their positions open and close. Owner and Finance staff are told about every credit or bonus
given or removed on a real account, wherever it was done (the CRM or MT5 Manager), because MT5 deals are read.
The bot token is TELEGRAM_BOT_TOKEN in .env.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.utils import timezone
from dotenv import dotenv_values

from mt5.manager_service import ManagerServiceError, get_manager_service

from .models import MONEY_ROLES, Setting, TelegramLink, TelegramMessage, has_role

logger = logging.getLogger(__name__)
_lock = threading.Lock()
CODE_LIFE = timezone.timedelta(hours=1)
MAX_PER_PASS = 100


class TelegramError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def token() -> str:
    value = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not value:   # added to .env after the server started: no restart needed
        value = (dotenv_values(settings.BASE_DIR / ".env").get("TELEGRAM_BOT_TOKEN") or "").strip()
    return value


def call(method: str, **params) -> object:
    """One Bot API call. Error texts never contain the token."""
    if sys.argv[1:2] == ["test"]:
        raise TelegramError("tests never reach Telegram")
    data = urllib.parse.urlencode(params).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token()}/{method}", data=data, timeout=20) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        raise TelegramError(f"Telegram refused ({exc.code}). " + ("Check the bot token." if exc.code in (401, 404) else ""), exc.code) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise TelegramError("Telegram could not be reached.") from None
    return body.get("result")


def bot_name() -> str:
    name = Setting.get("tg_bot_name")
    if not name:
        name = (call("getMe") or {}).get("username", "")
        Setting.set("tg_bot_name", name)
    return name


def connect_link(user) -> str:
    """A fresh one-time link that ties the Telegram chat that opens it to this user."""
    name = bot_name()
    link, _ = TelegramLink.objects.get_or_create(user=user)
    link.code, link.code_at = secrets.token_urlsafe(18), timezone.now()
    link.save(update_fields=["code", "code_at"])
    return f"https://t.me/{name}?start={link.code}"


def send(chat_id: str, text: str) -> None:
    call("sendMessage", chat_id=chat_id, text=text)


def waiting() -> list[dict]:
    """Chats that pressed Start without a code in the last 30 minutes, for a logged-in admin to recognise as their own."""
    try:
        rows = json.loads(Setting.get("tg_waiting") or "[]")
    except ValueError:
        return []
    return [r for r in rows if r.get("at", 0) >= timezone.now().timestamp() - 1800]


def _remember(chat_id: str, sender: dict) -> None:
    name = " ".join(filter(None, (sender.get("first_name"), sender.get("last_name")))) or "No name"
    if sender.get("username"):
        name += f" (@{sender['username']})"
    rows = [r for r in waiting() if r["chat"] != chat_id] + [{"chat": chat_id, "name": name[:80], "at": int(timezone.now().timestamp())}]
    Setting.set("tg_waiting", json.dumps(rows[-5:]))


def claim(user, chat_id: str) -> bool:
    """An admin says a waiting chat is theirs."""
    if not (user.is_staff and has_role(user, *MONEY_ROLES)) or chat_id not in [r["chat"] for r in waiting()]:
        return False
    TelegramLink.objects.filter(chat_id=chat_id).exclude(user=user).delete()
    TelegramLink.objects.update_or_create(user=user, defaults={"chat_id": chat_id, "code": "", "linked_at": timezone.now()})
    Setting.set("tg_waiting", json.dumps([r for r in waiting() if r["chat"] != chat_id]))
    send(chat_id, "Connected. You will get your alerts here. Send /stop to switch them off.")
    return True


def read_replies() -> int:
    """Handle people pressing Start (to connect) or sending /stop. Returns how many connected."""
    updates = call("getUpdates", offset=int(Setting.get("tg_offset") or 0), timeout=0) or []
    connected = 0
    for update in updates:
        Setting.set("tg_offset", str(update["update_id"] + 1))
        message = update.get("message") or {}
        chat, text = message.get("chat") or {}, (message.get("text") or "").strip()
        if chat.get("type") != "private":
            continue          # never post account details into a group
        chat_id = str(chat.get("id"))
        try:
            if text.startswith("/start "):
                link = TelegramLink.objects.filter(code=text.split(None, 1)[1], code_at__gte=timezone.now() - CODE_LIFE).first()
                if link is None:
                    send(chat_id, "This link is old or was already used. Press Connect in the CRM again.")
                    continue
                link.chat_id, link.code, link.linked_at = chat_id, "", timezone.now()
                link.save(update_fields=["chat_id", "code", "linked_at"])
                connected += 1
                send(chat_id, "Connected. You will get your alerts here. Send /stop to switch them off.")
            elif text == "/start" and not TelegramLink.objects.filter(chat_id=chat_id).exists():
                _remember(chat_id, message.get("from") or {})
                send(chat_id, "Almost there. Staff: open Telegram alerts in the CRM and press This is me. Clients: press Connect Telegram in the CRM and use the link it shows.")
            elif text == "/stop":
                if TelegramLink.objects.filter(chat_id=chat_id).delete()[0]:
                    send(chat_id, "Alerts are switched off.")
        except TelegramError as exc:
            logger.warning("telegram reply failed: %s", exc)
    return connected


def _admins() -> list[TelegramLink]:
    return [l for l in TelegramLink.objects.exclude(chat_id="").select_related("user")
            if l.user.is_active and l.user.is_staff and has_role(l.user, *MONEY_ROLES)]


def _position_text(d, account) -> str:
    lots = f"{d.volume_lots:g}"
    if d.entry == 0:
        return f"Position opened\n{'BUY' if d.action == 0 else 'SELL'} {lots} {d.symbol} at {d.price:g}\nAccount {account.login}"
    result = d.profit + d.swap + d.commission + d.fee
    return f"Position closed\n{d.symbol} {lots} lot(s) at {d.price:g}\nResult: {result:+,.2f} {account.currency}\nAccount {account.login}"


def _credit_text(d, user, state) -> str:
    what = "Bonus" if d.action == 6 else "Credit"
    text = (f"{what} {'given' if d.profit >= 0 else 'removed'}: {abs(d.profit):,.2f}\n"
            f"Account {d.login}" + (f" ({user.name})" if user and user.name else "") + f"\nMT5 deal #{d.ticket}")
    if state is not None:
        text += f"\nBalance {state.balance:,.2f} | Credit {state.credit:,.2f} | Equity {state.equity:,.2f}"
    return text + (f"\nComment: {d.comment}" if d.comment else "")


def send_alerts() -> int:
    """Announce what happened on MT5 since the last pass. The first pass only notes the time, so no history is sent."""
    from clients.models import TradingAccount
    admins = _admins()
    followed = {a.login: a for a in TradingAccount.objects.filter(status="active", client__user__telegram__linked_at__isnull=False)
                .exclude(client__user__telegram__chat_id="").select_related("client__user__telegram")}
    if not admins and not followed:
        Setting.set("tg_since", "")
        return 0
    with get_manager_service() as svc:
        now = svc.server_time()
        since = int(Setting.get("tg_since") or 0)
        if not since:
            Setting.set("tg_since", str(now))
            return 0
        deals = [d for d in svc.deals_in_group("*", since - 120, now + 60) if d.time >= since and d.action in (0, 1, 3, 6)]
        outbox = []   # (key, link, text)
        credits = [d for d in deals if d.action in (3, 6)] if admins else []
        if credits:
            users = {u.login: u for u in svc.users_in_group("*")}
            credits = [d for d in credits if d.login in users and not users[d.login].group.lower().startswith("demo")]
            states = svc.account_states(sorted({d.login for d in credits})) if credits else {}
            for d in credits:
                text = _credit_text(d, users[d.login], states.get(d.login))
                outbox += [(f"credit:{d.ticket}:{link.chat_id}", link, text) for link in admins]
        for d in deals:
            account = followed.get(d.login)
            if account is not None and d.action in (0, 1):
                link = account.client.user.telegram
                outbox.append((f"deal:{d.ticket}:{link.chat_id}", link, _position_text(d, account)))
    sent, all_done = 0, True
    done = set(TelegramMessage.objects.filter(key__in=[k for k, _, _ in outbox]).values_list("key", flat=True))
    for key, link, text in outbox:
        if key in done:
            continue
        if sent >= MAX_PER_PASS:
            all_done = False
            break
        try:
            send(link.chat_id, text)
        except TelegramError as exc:
            if exc.status == 403:                       # the person blocked the bot
                TelegramLink.objects.filter(pk=link.pk).delete()
                continue
            logger.warning("telegram alert not sent: %s", exc)
            all_done = False                            # tried again on the next pass
            continue
        TelegramMessage.objects.create(key=key)
        done.add(key)
        sent += 1
    if all_done:
        Setting.set("tg_since", str(now))
    TelegramMessage.objects.filter(sent_at__lt=timezone.now() - timezone.timedelta(days=7)).delete()
    return sent


def tick() -> str:
    """One pass: connections, then alerts. Safe to call often; does nothing without a bot token."""
    if not token() or not _lock.acquire(blocking=False):
        return ""
    try:
        connected = read_replies()
        return f"{connected} connected, {send_alerts()} alert(s) sent"
    except (TelegramError, ManagerServiceError) as exc:
        return str(exc)
    finally:
        _lock.release()
