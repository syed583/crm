"""Telegram alerts, through two separate bots.

* The admin bot (TELEGRAM_BOT_TOKEN) is for staff only: Owner and Finance are told about every credit or bonus given or
  removed on a real account, with who did it and the reference, wherever it was done (the CRM or MT5 Manager).
* The client bot (TELEGRAM_CLIENT_BOT_TOKEN) is for clients: each one is told about their own trades, money movements,
  bonus and account updates, and nobody else's. Credit is never sent to clients, and neither are passwords.

A Telegram bot cannot write to a phone number: each person presses Start once, from a Connect link in the CRM.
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
from django.db.models import Max
from django.utils import timezone
from dotenv import dotenv_values

from mt5.manager_service import ManagerServiceError, get_manager_service

from .access import level
from .models import MONEY_ROLES, ROLES, Setting, TelegramLink, TelegramMessage, has_role

logger = logging.getLogger(__name__)
_lock = threading.Lock()
CODE_LIFE = timezone.timedelta(hours=1)
MAX_PER_PASS = 100

ADMIN, CLIENT = "admin", "client"
TOKEN_NAME = {ADMIN: "TELEGRAM_BOT_TOKEN", CLIENT: "TELEGRAM_CLIENT_BOT_TOKEN"}
OFFSET_KEY = {ADMIN: "tg_offset", CLIENT: "tg_client_offset"}
NAME_KEY = {ADMIN: "tg_bot_name", CLIENT: "tg_client_bot_name"}
# what staff are told, and which roles hear it
STAFF_EVENTS = {
    "client_registered": ("New registration", ("Owner", "Sales")),
    "strategy_created": ("A client wants to be a social trader", ("Owner", "Finance")),
    "pamm_applied": ("A client asks to run a PAMM fund", ("Owner", "Finance")),
    "kyc_submitted": ("Identity documents waiting for review", ("Owner", "Compliance")),
    "deposit_requested": ("Deposit request", ("Owner", "Finance")),
    "withdrawal_requested": ("Withdrawal request", ("Owner", "Finance")),
    "transaction_failed": ("A money movement failed on MT5", ("Owner", "Finance")),
    "transfer_stuck": ("A transfer between accounts stopped half-way: check it now", ("Owner", "Finance")),
    "gateway_payment_held": ("A gateway payment needs a person", ("Owner", "Finance")),
    "ticket_opened": ("New support ticket", ("Owner", "Support")),
    "complaint_opened": ("New complaint", ("Owner", "Support", "Compliance")),
    "ticket_escalated": ("A ticket was escalated", ("Owner", "Compliance", "Finance")),
    "ib_applied": ("New partner application", ("Owner", "Sales")),
    "ib_payout_requested": ("A partner asks for a payout", ("Owner", "Finance")),
    "auto_account_failed": ("An automatic account could not be opened", ("Owner", "Compliance")),
    "login_locked": ("Many wrong passwords: login blocked for a while", ("Owner", "Compliance")),
    "wallet_transfer_failed": ("A wallet transfer failed", ("Owner", "Finance")),
    "ib_payout_failed": ("A partner payout failed", ("Owner", "Finance")),
    "bonus_failed": ("A bonus could not be given", ("Owner", "Finance")),
    "bonus_remove_failed": ("A bonus could not be removed", ("Owner", "Finance")),
    "bonus_release_failed": ("A bonus could not be released", ("Owner", "Finance")),
    "contest_prize_failed": ("A competition prize was not paid", ("Owner", "Finance")),
    "copy_fee_owner_unpaid": ("A trader's copy fee was not paid", ("Owner", "Finance")),
    "copy_trade_failed": ("A trade could not be copied or closed", ("Owner", "Finance")),
    "pamm_refund_failed": ("A PAMM refund failed", ("Owner", "Finance")),
    "pamm_payout_failed": ("A PAMM payout failed", ("Owner", "Finance")),
}
# which part of the admin each event belongs to; anything not listed is about money
EVENT_AREAS = {"client_registered": "clients", "auto_account_failed": "clients", "kyc_submitted": "kyc", "ticket_opened": "support",
               "complaint_opened": "support", "ticket_escalated": "support", "ib_applied": "ib", "ib_payout_requested": "ib",
               "ib_payout_failed": "ib", "strategy_created": "trading", "pamm_applied": "trading", "copy_fee_owner_unpaid": "trading", "copy_trade_failed": "trading",
               "pamm_refund_failed": "trading", "pamm_payout_failed": "trading", "login_locked": "security"}
CLIENT_EVENTS = ("account_created", "kyc_approved", "kyc_rejected", "password_reset", "payment_page_failed", "deposit_requested",
                 "withdrawal_requested", "transaction_rejected", "wallet_credit", "copy_notice")


class TelegramError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def token(bot: str = ADMIN) -> str:
    name = TOKEN_NAME[bot]
    value = os.environ.get(name, "").strip()
    if not value:   # added to .env after the server started: no restart needed
        value = (dotenv_values(settings.BASE_DIR / ".env").get(name) or "").strip()
    return value


def ready(bot: str) -> bool:
    """A client bot that is really the admin bot would mix the two, so it counts as not set up."""
    return bool(token(bot)) and (bot == ADMIN or token(CLIENT) != token(ADMIN))


def bot_of(user) -> str:
    return ADMIN if user.is_staff else CLIENT


def call(method: str, bot: str = ADMIN, **params) -> object:
    """One Bot API call. Error texts never contain the token."""
    if sys.argv[1:2] == ["test"]:
        raise TelegramError("tests never reach Telegram")
    data = urllib.parse.urlencode(params).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token(bot)}/{method}", data=data, timeout=20) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        raise TelegramError(f"Telegram refused ({exc.code}). " + ("Check the bot token." if exc.code in (401, 404) else ""), exc.code) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise TelegramError("Telegram could not be reached.") from None
    return body.get("result")


def bot_name(bot: str) -> str:
    name = Setting.get(NAME_KEY[bot])
    if not name:
        name = (call("getMe", bot=bot) or {}).get("username", "")
        Setting.set(NAME_KEY[bot], name)
    return name


def connect_link(user) -> str:
    """A one-time link that ties the Telegram chat that opens it to this user. Pressing Connect again keeps the same link."""
    name = bot_name(bot_of(user))
    link, _ = TelegramLink.objects.get_or_create(user=user)
    if not link.code or not link.code_at or timezone.now() - link.code_at > CODE_LIFE / 2:
        link.code, link.code_at = secrets.token_urlsafe(18), timezone.now()
        link.save(update_fields=["code", "code_at"])
    return f"https://t.me/{name}?start={link.code}"


def app_link(url: str) -> str:
    """The same link for the installed Telegram app, which opens the bot without going through a web page."""
    name, _, code = url.removeprefix("https://t.me/").partition("?start=")
    return f"tg://resolve?domain={name}&start={code}"


def send(chat_id: str, text: str, bot: str = ADMIN) -> None:
    call("sendMessage", bot=bot, chat_id=chat_id, text=text)


def links_of(chat_id: str, bot: str):
    """This chat's links on one bot. A person has the same chat number on every bot, so the two are kept apart."""
    return TelegramLink.objects.filter(chat_id=chat_id, user__is_staff=bot == ADMIN)


def waiting() -> list[dict]:
    """Chats that pressed Start on the admin bot without a code in the last 30 minutes, for an admin to recognise."""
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
    """Taking over a chat that pressed Start without a code is switched off: anyone can press Start under any name, so a
    staff member could connect a stranger's chat by mistake and send staff alerts to it. Staff connect with their own
    one-time link (connect_link), which proves the chat is theirs."""
    return False


def _old_claim(user, chat_id: str) -> bool:  # pragma: no cover - kept for reference, not used
    if not (user.is_staff and has_role(user, *ROLES)) or chat_id not in [r["chat"] for r in waiting()]:
        return False
    links_of(chat_id, ADMIN).exclude(user=user).delete()
    TelegramLink.objects.update_or_create(user=user, defaults={"chat_id": chat_id, "code": "", "linked_at": timezone.now()})
    Setting.set("tg_waiting", json.dumps([r for r in waiting() if r["chat"] != chat_id]))
    send(chat_id, "Connected. You will get your alerts here. Send /stop to switch them off.")
    return True


def read_replies(bot: str = ADMIN) -> int:
    """Handle people pressing Start (to connect) or sending /stop on one bot. Returns how many connected."""
    updates = call("getUpdates", bot=bot, offset=int(Setting.get(OFFSET_KEY[bot]) or 0), timeout=0) or []
    connected = 0
    for update in updates:
        Setting.set(OFFSET_KEY[bot], str(update["update_id"] + 1))
        message = update.get("message") or {}
        chat, text = message.get("chat") or {}, (message.get("text") or "").strip()
        if chat.get("type") != "private":
            continue          # never post account details into a group
        chat_id = str(chat.get("id"))
        try:
            if text.startswith("/start "):
                link = TelegramLink.objects.select_related("user").filter(code=text.split(None, 1)[1], code_at__gte=timezone.now() - CODE_LIFE).first()
                if link is None and links_of(chat_id, bot).exists():
                    continue      # already connected (the same press read twice)
                if link is None or bot_of(link.user) != bot:
                    send(chat_id, "This link is old or was already used. Press Connect in the CRM again.", bot)
                    continue
                link.chat_id, link.code, link.linked_at = chat_id, "", timezone.now()
                link.save(update_fields=["chat_id", "code", "linked_at"])
                connected += 1
                send(chat_id, "Connected. You will get your alerts here. Send /stop to switch them off.", bot)
            elif text == "/start" and not links_of(chat_id, bot).exists():
                if bot == ADMIN:
                    _remember(chat_id, message.get("from") or {})
                    send(chat_id, "This bot is for staff only. Staff: open Telegram alerts in the CRM and press This is me.", bot)
                else:
                    send(chat_id, "To connect, log in to your account, open Telegram alerts, press Connect Telegram and use the link or line shown there.", bot)
            elif text == "/stop":
                if links_of(chat_id, bot).delete()[0]:
                    send(chat_id, "Alerts are switched off.", bot)
        except TelegramError as exc:
            logger.warning("telegram reply failed: %s", exc)
    return connected


def _admins() -> list[TelegramLink]:
    return [l for l in TelegramLink.objects.exclude(chat_id="").filter(user__is_staff=True).select_related("user")
            if l.user.is_active and has_role(l.user, *MONEY_ROLES) and level(l.user, "money") != "none"]


def _staff() -> list[TelegramLink]:
    return [l for l in TelegramLink.objects.exclude(chat_id="").filter(user__is_staff=True, user__is_active=True).select_related("user")
            if has_role(l.user, *ROLES)]


def tell_staff(text: str, *, roles=("Owner",)) -> int:
    """Send one message now to connected staff with any of these roles."""
    if not ready(ADMIN):
        return 0
    sent = 0
    for link in _staff():
        if has_role(link.user, *roles):
            try:
                send(link.chat_id, text)
                sent += 1
            except TelegramError as exc:
                logger.warning("telegram not sent: %s", exc)
    return sent


def _staff_event_text(e) -> str:
    title, _ = STAFF_EVENTS[e.action]
    parts = [title]
    if e.client:
        parts.append(f"{e.client} ({e.client.country})")
    if e.account:
        parts.append(f"Account {e.account.login}")
    if e.action in ("deposit_requested", "withdrawal_requested"):
        words = e.detail.split()
        parts.append(" ".join(words[:2]) + (f" by {words[3]}" if len(words) > 3 else ""))     # never bank details or references
    elif e.action not in ("client_registered", "kyc_submitted", "ib_applied"):
        parts.append(e.detail)
    return "\n".join(parts)


def _staff_alerts(staff: list[TelegramLink]) -> tuple[list, int]:
    """Operational events recorded since the last pass, each to the roles that deal with it."""
    from clients.models import AuditLog
    if not staff:
        Setting.set("tg_staff_event", "")
        return [], 0
    newest = AuditLog.objects.aggregate(m=Max("id"))["m"] or 0
    mark = Setting.get("tg_staff_event")
    if not mark:
        Setting.set("tg_staff_event", str(newest or -1))
        return [], 0
    outbox = []
    for e in AuditLog.objects.filter(id__gt=int(mark), id__lte=newest, action__in=list(STAFF_EVENTS)).select_related("client__user", "account").order_by("id"):
        roles = STAFF_EVENTS[e.action][1]
        area = EVENT_AREAS.get(e.action, "money")
        outbox += [(f"staff:{e.id}:{l.chat_id}", ADMIN, l, _staff_event_text(e)) for l in staff
                   if has_role(l.user, *roles) and level(l.user, area) != "none"]
    return outbox, newest


def _followers() -> dict[int, TelegramLink]:
    """{client id: link} of the clients who connected the client bot."""
    links = TelegramLink.objects.exclude(chat_id="").filter(user__is_staff=False, user__is_active=True, user__client__isnull=False)
    return {l.user.client.pk: l for l in links.select_related("user__client")}


def _price(value: float) -> str:
    """Every digit a quote has (1.08543, 98765.43), without float noise or trailing zeros."""
    return f"{value:.5f}".rstrip("0").rstrip(".")


def _position_text(d, account) -> str:
    lots = f"{d.volume_lots:g}"
    if d.entry == 0:
        return f"Position opened\n{'BUY' if d.action == 0 else 'SELL'} {lots} {d.symbol} at {_price(d.price)}\nAccount {account.login}"
    result = d.profit + d.swap + d.commission + d.fee
    return f"Position closed\n{d.symbol} {lots} lot(s) at {_price(d.price)}\nResult: {result:+,.2f} {account.currency}\nAccount {account.login}"


def _figures(state) -> str:
    return "" if state is None else f"\nBalance {state.balance:,.2f} | Credit {state.credit:,.2f} | Equity {state.equity:,.2f}"


def _money_text(d, account, state) -> str:
    kind = {2: "Money", 6: "Bonus"}[d.action]
    way = ("added" if d.profit >= 0 else "taken out" if d.action == 2 else "removed")
    return f"{kind} {way}: {abs(d.profit):,.2f} {account.currency}\nAccount {account.login}" + _figures(state)


def _records(tickets: list[int]) -> dict[int, tuple[str, str]]:
    """{MT5 deal: (who did it, reference)} for the movements made through the CRM."""
    from clients.history import who_added
    return who_added(tickets)


def _credit_text(d, user, state, record) -> str:
    what = "Bonus" if d.action == 6 else "Credit"
    by, reference = record or (f"MT5 Manager login {d.dealer}" if d.dealer else "MT5 Manager", d.comment)
    text = (f"{what} {'given' if d.profit >= 0 else 'removed'}: {abs(d.profit):,.2f}\n"
            f"Account {d.login}" + (f" ({user.name})" if user and user.name else "") +
            f"\nBy: {by}\nReference: {reference or 'none given'}\nMT5 deal #{d.ticket}")
    return text + _figures(state).replace("\nBalance", "\nNow: balance")


def _event_text(e) -> str:
    """A client's account update, from what the CRM recorded. Never a password."""
    account = e.account
    if e.action == "account_created" and account:
        return f"Your {account.get_kind_display().lower()} account {account.login} is ready. Leverage 1:{account.leverage}.\nLog in to the CRM for the server and passwords."
    if e.action == "copy_notice":
        return e.detail
    if e.action == "copy_trade":
        return e.detail + (f"\nAccount {account.login}" if account else "")
    if e.action == "kyc_approved":
        return "Your identity verification is approved."
    if e.action == "kyc_rejected":
        return "Your identity verification was not accepted." + (f"\nReason: {e.detail}" if e.detail else "")
    if e.action == "password_reset" and account:
        return f"The trading password of account {account.login} was reset. If this was not you, contact support now."
    if e.action == "payment_page_failed":
        return f"We could not open the payment page for your deposit of {e.detail}. Nothing was charged." + (f"\nAccount {account.login}" if account else "") + "\nPlease try again or choose another method."
    if e.action in ("deposit_requested", "withdrawal_requested"):
        words = e.detail.split()
        if e.action == "deposit_requested" and len(words) > 3 and words[2] == "via" and words[3] in ("rameepay", "xlink_vnd", "xlink_idr", "xlink_myr"):
            return ""         # an online payment is not "received" until its payment page opens; a failure gets its own alert
        amount = " ".join(words[:2])
        return f"We received your {e.action.split('_')[0]} request: {amount}" + (f"\nAccount {account.login}" if account else "")
    if e.action == "transaction_rejected":
        return "Your deposit or withdrawal request was declined." + (f"\nAccount {account.login}" if account else "") + "\nOpen the CRM to see why."
    if e.action == "wallet_credit":
        return f"Added to your CRM wallet: {e.detail.split()[0]}"
    return ""


def _mt5_alerts(admins, followers) -> tuple[list, int]:
    """Alerts for MT5 deals since the last pass, and the server time to remember if they all go out."""
    from clients.models import TradingAccount
    mine = {a.login: a for a in TradingAccount.objects.filter(status="active", client_id__in=list(followers))}
    if not admins and not mine:
        Setting.set("tg_since", "")
        return [], 0
    outbox = []   # (key, bot, link, text)
    waiting_for_record = False
    with get_manager_service() as svc:
        now = svc.server_time()
        since = int(Setting.get("tg_since") or 0)
        if not since:               # the first pass only notes the time, so no history is sent
            Setting.set("tg_since", str(now))
            return [], 0
        deals = [d for d in svc.deals_in_group("*", since - 120, now + 60) if d.time >= since and d.action in (0, 1, 2, 3, 6)]
        credits = [d for d in deals if d.action in (3, 6)] if admins else []
        money = [d for d in deals if d.action in (2, 6) and d.login in mine]      # never credit
        states = svc.account_states(sorted({d.login for d in credits + money})) if credits or money else {}
        if credits:
            users = {u.login: u for u in svc.users_in_group("*")}
            records = _records([d.ticket for d in credits])
            for d in credits:
                user = users.get(d.login)
                if user is None or user.group.lower().startswith("demo"):
                    continue
                if d.ticket not in records and d.comment.startswith("CRM") and now - d.time < 90:
                    waiting_for_record = True       # the CRM is still saving who did it: next pass
                    continue
                text = _credit_text(d, user, states.get(d.login), records.get(d.ticket))
                outbox += [(f"credit:{d.ticket}:{link.chat_id}", ADMIN, link, text) for link in admins]
        for d in deals:
            account = mine.get(d.login)
            if account is None or d.action == 3:
                continue
            link = followers[account.client_id]
            text = _position_text(d, account) if d.action in (0, 1) else _money_text(d, account, states.get(d.login))
            outbox.append((f"deal:{d.ticket}:{link.chat_id}", CLIENT, link, text))
    return outbox, 0 if waiting_for_record else now


def _crm_alerts(followers) -> tuple[list, int]:
    """Account updates the CRM recorded since the last pass, and the record number to remember."""
    from clients.models import AuditLog
    if not followers:
        Setting.set("tg_event", "")
        return [], 0
    newest = AuditLog.objects.aggregate(m=Max("id"))["m"] or 0
    mark = Setting.get("tg_event")
    if not mark:
        Setting.set("tg_event", str(newest or -1))
        return [], 0
    outbox = []
    events = AuditLog.objects.filter(id__gt=int(mark), id__lte=newest, action__in=CLIENT_EVENTS, client_id__in=list(followers))
    for e in events.select_related("account").order_by("id"):
        link, text = followers[e.client_id], _event_text(e)
        if text:
            outbox.append((f"event:{e.id}:{link.chat_id}", CLIENT, link, text))
    return outbox, newest


def send_alerts() -> int:
    """Announce what happened since the last pass."""
    admins = _admins() if ready(ADMIN) else []
    followers = _followers() if ready(CLIENT) else {}
    crm, newest = _crm_alerts(followers)
    team, team_newest = _staff_alerts(_staff() if ready(ADMIN) else [])
    mt5, now = _mt5_alerts(admins, followers)
    outbox = team + crm + mt5
    sent, all_done = 0, True
    done = set(TelegramMessage.objects.filter(key__in=[o[0] for o in outbox]).values_list("key", flat=True))
    for key, bot, link, text in outbox:
        if key in done:
            continue
        if sent >= MAX_PER_PASS:
            all_done = False
            break
        try:
            send(link.chat_id, text, bot)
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
        if now:
            Setting.set("tg_since", str(now))
        if newest:
            Setting.set("tg_event", str(newest))
        if team_newest:
            Setting.set("tg_staff_event", str(team_newest))
    TelegramMessage.objects.filter(sent_at__lt=timezone.now() - timezone.timedelta(days=7)).delete()
    return sent


def tick() -> str:
    """One pass: connections on both bots, then alerts. Safe to call often; does nothing without a bot token."""
    bots = [b for b in (ADMIN, CLIENT) if ready(b)]
    if not bots or not _lock.acquire(blocking=False):
        return ""
    try:
        connected, problems = 0, []
        for bot in bots:
            try:
                connected += read_replies(bot)
            except TelegramError as exc:
                problems.append(f"{bot} bot: {exc}")
        try:
            sent = send_alerts()
        except (TelegramError, ManagerServiceError) as exc:
            return "; ".join(problems + [str(exc)])
        return "; ".join([f"{connected} connected, {sent} alert(s) sent"] + problems)
    finally:
        _lock.release()
