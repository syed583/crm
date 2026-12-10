"""Two bots: staff get credit alerts on one, each client gets their own trades and account updates on the other."""

import time
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, TradingAccount, log
from clients.tests import make_owner
from core import telegram
from core.models import Setting, TelegramLink
from mt5.manager_service import DealInfo, _FAKE_ACCOUNTS
from mt5.models import MT5Group


class FakeBots:
    def __init__(self):
        self.sent, self.updates, self.refuse, self.n = [], {"admin": [], "client": []}, None, 0

    def __call__(self, method, bot="admin", **params):
        if method == "getMe":
            return {"username": f"crm_{bot}_bot"}
        if method == "getUpdates":
            out, self.updates[bot] = self.updates[bot], []
            return out
        if self.refuse:
            raise self.refuse
        self.sent.append((bot, str(params["chat_id"]), params["text"]))
        return {}

    def start(self, bot, chat, text, kind="private"):
        self.n += 1
        self.updates[bot].append({"update_id": self.n, "message": {"chat": {"id": chat, "type": kind}, "text": text}})

    def to(self, bot, chat):
        return [t for b, c, t in self.sent if b == bot and c == str(chat)]


@override_settings(CRM_MT5_FAKE="1")
class TelegramTests(TestCase):
    def setUp(self):
        saved = dict(_FAKE_ACCOUNTS)
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        self.bots = FakeBots()
        for target, value in (("core.telegram.call", self.bots), ("core.telegram.token", lambda bot="admin": f"token-{bot}")):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.owner = make_owner(get_user_model().objects.create_user("o", password="p" * 12, is_staff=True))
        self.group = MT5Group.objects.create(name="real\\x", currency="USD")
        self.amy, self.amy_client = self.person("amy@x.io", 777)
        self.bob, self.bob_client = self.person("bob@x.io", 666)
        _FAKE_ACCOUNTS[888] = {"name": "Demo", "email": "", "group": "demo\\d", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []}

    def person(self, email, login):
        user = get_user_model().objects.create_user(email, password="p" * 12, email=email, first_name=email[:3].title())
        client = Client.objects.create(user=user, country="AE")
        TradingAccount.objects.create(client=client, login=login, group=self.group, kind="live", leverage=100, currency="USD", backend="fake")
        _FAKE_ACCOUNTS[login] = {"name": user.first_name + " A", "email": "", "group": "real\\x", "leverage": 100, "balance": 1000.0, "credit": 200.0, "deals": []}
        return user, client

    def connect(self, user, chat):
        bot = telegram.bot_of(user)
        code = telegram.connect_link(user).split("start=")[1]
        self.bots.start(bot, chat, f"/start {code}")
        telegram.read_replies(bot)
        return code

    def deal(self, login, action, profit=0.0, entry=0, symbol="", ticket=1):
        _FAKE_ACCOUNTS[login]["deals"].append(DealInfo(ticket=ticket, time=int(time.time()) + 1, action=action, entry=entry, symbol=symbol,
                                                       volume_lots=0.5 if symbol else 0, price=1.2 if symbol else 0, profit=profit, swap=0, commission=0, comment=""))

    def begin(self):
        telegram.send_alerts()                      # the first pass only notes where to start
        Setting.set("tg_since", str(int(time.time())))
        self.bots.sent.clear()

    def test_each_bot_has_its_own_link(self):
        self.assertIn("t.me/crm_admin_bot?", telegram.connect_link(self.owner))
        code = telegram.connect_link(self.amy).split("start=")[1]
        self.assertIn("t.me/crm_client_bot?", telegram.connect_link(self.bob))
        self.bots.start("admin", 11, f"/start {code}")       # a client's code on the staff bot
        telegram.read_replies("admin")
        self.bots.start("client", 5, f"/start {code}", kind="group")
        telegram.read_replies("client")
        self.assertFalse(TelegramLink.objects.exclude(chat_id="").exists())
        self.bots.start("client", 11, f"/start {code}")
        telegram.read_replies("client")
        self.bots.start("client", 99, f"/start {code}")      # somebody else reusing the link
        telegram.read_replies("client")
        self.assertEqual(TelegramLink.objects.get(user=self.amy).chat_id, "11")

    def test_who_gets_what(self):
        self.deal(777, 0, symbol="EURUSD", ticket=1)
        _FAKE_ACCOUNTS[777]["deals"][-1].time -= 600          # before anyone connects
        self.connect(self.amy, 11)
        self.connect(self.owner, 22)
        self.begin()
        self.deal(777, 0, symbol="XAUUSD", ticket=2)
        self.deal(777, 1, profit=42.5, entry=1, symbol="XAUUSD", ticket=3)
        self.deal(777, 3, profit=200.0, ticket=4)
        self.deal(777, 2, profit=-50.0, ticket=5)
        self.deal(666, 0, symbol="GBPUSD", ticket=6)           # Bob is not connected
        self.deal(888, 3, profit=999.0, ticket=7)              # demo credit is not announced to staff
        log("kyc_approved", client=self.amy_client)
        log("withdrawal_requested", client=self.amy_client, account=self.amy_client.accounts.get(), detail="50 USD via bank AE0000 secret-ref")
        log("password_reset", client=self.bob_client, account=self.bob_client.accounts.get())
        telegram.send_alerts()
        mine, staff = "\n".join(self.bots.to("client", 11)), self.bots.to("admin", 22)
        for text in ("identity verification is approved", "withdrawal request: 50 USD", "BUY 0.5 XAUUSD at 1.2", "Result: +42.50 USD",
                     "Money taken out: 50.00 USD", "Balance 1,000.00 | Credit 200.00"):
            self.assertIn(text, mine)
        for secret in ("GBPUSD", "666", "secret-ref", "Credit added"):     # nothing of anyone else, no bank details, no credit alert
            self.assertNotIn(secret, mine)
        self.assertEqual(len(staff), 2)                        # the withdrawal request, and the credit
        self.assertIn("Withdrawal request", staff[0])
        self.assertNotIn("secret-ref", staff[0])
        for text in ("Credit given: 200.00", "Account 777 (Amy A)", "By: MT5 Manager", "Reference: none given", "MT5 deal #4"):
            self.assertIn(text, staff[1])
        self.assertEqual({(b, c) for b, c, _ in self.bots.sent}, {("client", "11"), ("admin", "22")})
        self.assertEqual(telegram.send_alerts(), 0)            # never twice

    def test_failed_send_is_retried_and_a_blocked_chat_is_dropped(self):
        self.connect(self.amy, 11)
        self.begin()
        self.deal(777, 0, symbol="EURUSD", ticket=9)
        self.bots.refuse = telegram.TelegramError("down")
        self.assertEqual(telegram.send_alerts(), 0)
        self.bots.refuse = None
        self.assertEqual(telegram.send_alerts(), 1)
        self.deal(777, 0, symbol="EURUSD", ticket=10)
        self.bots.refuse = telegram.TelegramError("blocked", 403)
        telegram.send_alerts()
        self.assertFalse(TelegramLink.objects.exists())

    def test_same_token_for_both_means_no_client_alerts(self):
        with mock.patch("core.telegram.token", lambda bot="admin": "one-token"):
            self.assertTrue(telegram.ready("admin"))
            self.assertFalse(telegram.ready("client"))

    def test_pages_and_claim(self):
        self.client.force_login(self.amy)
        r = self.client.post(reverse("telegram_page"), {"action": "connect"})
        self.assertContains(r, "https://t.me/crm_client_bot?start=")
        self.assertNotContains(r, "staff</b> bot")
        self.bots.start("client", 33, "/start")                 # a plain Start on the client bot is never claimable
        telegram.read_replies("client")
        self.assertEqual(telegram.waiting(), [])
        self.bots.start("admin", 44, "/start")
        telegram.read_replies("admin")
        self.client.post(reverse("telegram_page"), {"action": "claim", "chat": "44"})
        self.assertFalse(TelegramLink.objects.filter(chat_id="44").exists())     # a client cannot take a staff chat
        self.client.force_login(self.owner)                     # a stranger's chat that pressed Start can never be taken over
        self.assertNotContains(self.client.get(reverse("telegram_page")), "This is me")
        self.client.post(reverse("telegram_page"), {"action": "claim", "chat": "44"})
        self.assertFalse(TelegramLink.objects.filter(chat_id="44").exists())

    def test_connect_page_notices_start_by_itself(self):
        self.client.force_login(self.amy)
        first = self.client.post(reverse("telegram_page"), {"action": "connect"})
        code = TelegramLink.objects.get(user=self.amy).code
        self.assertContains(first, f"tg://resolve?domain=crm_client_bot&amp;start={code}")
        self.client.post(reverse("telegram_page"), {"action": "connect"})          # pressing again keeps the same link
        self.assertEqual(TelegramLink.objects.get(user=self.amy).code, code)
        self.assertEqual(self.client.get(reverse("telegram_status")).json(), {"connected": False})
        self.bots.start("client", 11, f"/start {code}")
        self.assertEqual(self.client.get(reverse("telegram_status")).json(), {"connected": True})
        self.bots.start("client", 11, f"/start {code}")                             # the same press read twice
        telegram.read_replies("client")
        self.assertEqual(len(self.bots.to("client", 11)), 1)

    def test_prices_keep_their_digits(self):
        self.assertEqual([telegram._price(v) for v in (1.0854300000000001, 98765.43, 149.1, 3758.0)], ["1.08543", "98765.43", "149.1", "3758"])

    def test_admin_alert_names_who_did_it_and_the_reference(self):
        from clients.desk import move_money
        self.connect(self.amy, 11)
        self.connect(self.owner, 22)
        self.begin()
        move_money(777, "add_credit", Decimal("5"), reference="CR-9 approved", note="", method="internal", actor=self.owner)
        move_money(777, "remove_credit", Decimal("5"), reference="CR-9 undo", note="", method="internal", actor=self.owner)
        telegram.send_alerts()
        added, removed = self.bots.to("admin", 22)
        for text in ("Credit given: 5.00", "By: o (CRM)", "Reference: CR-9 approved"):
            self.assertIn(text, added)
        self.assertIn("Credit removed: 5.00", removed)
        self.assertIn("Reference: CR-9 undo", removed)
        self.assertEqual(self.bots.to("client", 11), [])           # the client hears nothing about credit
