"""Connecting a Telegram chat, position alerts to the client and credit alerts to Owner/Finance."""

import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, TradingAccount
from clients.tests import make_owner
from core import telegram
from core.models import Setting, TelegramLink
from mt5.manager_service import DealInfo, _FAKE_ACCOUNTS
from mt5.models import MT5Group


class FakeBot:
    def __init__(self):
        self.sent, self.updates, self.refuse = [], [], None

    def __call__(self, method, **params):
        if method == "getMe":
            return {"username": "crm_test_bot"}
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return out
        if self.refuse:
            raise self.refuse
        self.sent.append((str(params["chat_id"]), params["text"]))
        return {}

    def start(self, chat, text, kind="private"):
        self.updates.append({"update_id": len(self.sent) + len(self.updates) + 1, "message": {"chat": {"id": chat, "type": kind}, "text": text}})


@override_settings(CRM_MT5_FAKE="1")
class TelegramTests(TestCase):
    def setUp(self):
        saved = dict(_FAKE_ACCOUNTS)
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        self.bot = FakeBot()
        for target, value in (("core.telegram.call", self.bot), ("core.telegram.token", lambda: "t")):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.owner = make_owner(get_user_model().objects.create_user("o", password="p" * 12, is_staff=True))
        u = get_user_model().objects.create_user("amy@x.io", password="p" * 12, email="amy@x.io", first_name="Amy")
        client = Client.objects.create(user=u, country="AE")
        group = MT5Group.objects.create(name="real\\x", currency="USD")
        TradingAccount.objects.create(client=client, login=777, group=group, kind="live", leverage=100, currency="USD", backend="fake")
        self.amy = u
        _FAKE_ACCOUNTS[777] = {"name": "Amy A", "email": "", "group": "real\\x", "leverage": 100, "balance": 1000.0, "credit": 200.0, "deals": []}
        _FAKE_ACCOUNTS[888] = {"name": "Other", "email": "", "group": "demo\\d", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []}

    def connect(self, user, chat):
        code = telegram.connect_link(user).split("start=")[1]
        self.bot.start(chat, f"/start {code}")
        telegram.read_replies()
        return code

    def deal(self, login, action, profit=0.0, entry=0, symbol="", ticket=1):
        _FAKE_ACCOUNTS[login]["deals"].append(DealInfo(ticket=ticket, time=int(time.time()) + 1, action=action, entry=entry, symbol=symbol,
                                                       volume_lots=0.5 if symbol else 0, price=1.2 if symbol else 0, profit=profit, swap=0, commission=0, comment=""))

    def test_connect_link_works_once_and_not_in_groups(self):
        code = telegram.connect_link(self.amy).split("start=")[1]
        self.bot.start(5, f"/start {code}", kind="group")
        telegram.read_replies()
        self.assertEqual(TelegramLink.objects.get(user=self.amy).chat_id, "")
        self.bot.start(11, "/start")                    # pressed Start without the code
        telegram.read_replies()
        self.assertIn("This is me", self.bot.sent[-1][1])
        self.assertEqual(TelegramLink.objects.get(user=self.amy).chat_id, "")
        self.bot.start(11, f"/start {code}")
        telegram.read_replies()
        self.bot.start(99, f"/start {code}")           # somebody else reusing the link
        telegram.read_replies()
        self.assertEqual(TelegramLink.objects.get(user=self.amy).chat_id, "11")

    def test_alerts(self):
        self.deal(777, 0, symbol="EURUSD", ticket=1)      # before anyone connects
        _FAKE_ACCOUNTS[777]["deals"][-1].time -= 600
        self.connect(self.amy, 11)
        self.connect(self.owner, 22)
        telegram.send_alerts()                            # first pass only notes the time
        Setting.set("tg_since", str(int(time.time())))
        self.bot.sent.clear()
        self.deal(777, 0, symbol="XAUUSD", ticket=2)
        self.deal(777, 1, profit=42.5, entry=1, symbol="XAUUSD", ticket=3)
        self.deal(777, 3, profit=200.0, ticket=4)
        self.deal(888, 3, profit=999.0, ticket=5)         # demo credit is not announced
        self.assertEqual(telegram.send_alerts(), 3)
        mine = [t for c, t in self.bot.sent if c == "11"]
        admin = [t for c, t in self.bot.sent if c == "22"]
        self.assertIn("BUY 0.5 XAUUSD at 1.2", mine[0])
        self.assertIn("Result: +42.50 USD", mine[1])
        self.assertEqual(len(admin), 1)
        for text in ("Credit given: 200.00", "Account 777 (Amy A)", "MT5 deal #4", "Balance 1,000.00 | Credit 200.00"):
            self.assertIn(text, admin[0])
        Setting.set("tg_since", str(int(time.time()) - 60))
        self.assertEqual(telegram.send_alerts(), 0)       # never the same trade twice

    def test_failed_send_is_retried_and_a_blocked_chat_is_dropped(self):
        self.connect(self.amy, 11)
        Setting.set("tg_since", str(int(time.time())))
        self.deal(777, 0, symbol="EURUSD", ticket=9)
        self.bot.refuse = telegram.TelegramError("down")
        self.assertEqual(telegram.send_alerts(), 0)
        self.bot.refuse = None
        self.assertEqual(telegram.send_alerts(), 1)
        self.deal(777, 0, symbol="EURUSD", ticket=10)
        self.bot.refuse = telegram.TelegramError("blocked", 403)
        telegram.send_alerts()
        self.assertFalse(TelegramLink.objects.exists())

    def test_page(self):
        self.client.force_login(self.amy)
        r = self.client.post(reverse("telegram_page"), {"action": "connect"})
        self.assertContains(r, "https://t.me/crm_test_bot?start=")
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("telegram_page")), "whenever credit or a bonus")

    def test_admin_can_recognise_a_chat_that_only_pressed_start(self):
        self.bot.start(33, "/start")
        telegram.read_replies()
        self.client.force_login(self.amy)                    # a client never sees or takes waiting chats
        self.assertNotContains(self.client.get(reverse("telegram_page")), "This is me")
        self.client.post(reverse("telegram_page"), {"action": "claim", "chat": "33"})
        self.assertFalse(TelegramLink.objects.filter(chat_id="33").exists())
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("telegram_page")), "This is me")
        self.client.post(reverse("telegram_page"), {"action": "claim", "chat": "33"})
        self.assertEqual(TelegramLink.objects.get(user=self.owner).chat_id, "33")
        self.assertEqual(telegram.waiting(), [])
