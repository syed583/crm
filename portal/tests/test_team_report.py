"""The team report's figures and sending, and operational Telegram alerts by role."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, TradingAccount, Transaction, log
from clients.tests import make_owner
from core import telegram
from core.models import Setting, TelegramLink
from core.tests.test_access import PASSWORD, staff
from core.tests.test_telegram import FakeBots
from mt5.models import MT5Group
from portal import team_report


@override_settings(CRM_MT5_FAKE="1")
class TeamReportTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))
        user = get_user_model().objects.create_user("amy@x.io", password=PASSWORD, email="amy@x.io", first_name="Amy")
        self.amy = Client.objects.create(user=user, country="India")
        group = MT5Group.objects.create(name="real\\x", currency="USD")
        self.account = TradingAccount.objects.create(client=self.amy, login=777, group=group, kind="live", leverage=100, currency="USD", backend="fake")
        for type_, amount, method in (("deposit", 500, "bank"), ("withdrawal", 100, "bank"), ("deposit", 999, "internal")):
            Transaction.objects.create(client=self.amy, account=self.account, type=type_, amount=Decimal(amount), method=method,
                                       status="completed", reviewed_at=timezone.now())

    def test_figures_page_and_sending_once(self):
        today = timezone.localdate()
        r = team_report.build(today, today)
        self.assertEqual((r["registrations"], r["first_deposits"], r["conversion"], r["deposits"], r["withdrawals"], r["net"]),
                         (1, 1, 100.0, Decimal("500"), Decimal("100"), Decimal("400")))
        self.client.force_login(self.owner)
        self.client.post(reverse("team_report"), {"daily": "on", "emails": "boss@co.io, not-an-address"})
        self.assertContains(self.client.get(reverse("team_report") + "?period=today"), "500.00 (1)")
        self.assertEqual(self.client.get(reverse("team_report") + "?period=today&csv=1")["Content-Type"], "text/csv")
        tomorrow = today + timedelta(days=1)
        self.assertEqual(team_report.send_due(tomorrow), "1 sent")
        self.assertEqual((mail.outbox[0].to, "Deposits: 500.00" in mail.outbox[0].body), (["boss@co.io"], True))
        self.assertEqual(team_report.send_due(tomorrow), "nothing due")
        self.client.force_login(staff("Sales"))
        self.client.post(reverse("team_report"), {"emails": "me@evil.io"})
        self.assertEqual(Setting.get("team_report_emails"), "boss@co.io, not-an-address")

    def test_telegram_events_reach_the_right_roles(self):
        bots = FakeBots()
        for target, value in (("core.telegram.call", bots), ("core.telegram.token", lambda bot="admin": f"t-{bot}")):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        people = {"11": self.owner, "22": staff("Compliance"), "33": staff("Support"), "44": staff("Sales")}
        for chat, user in people.items():
            TelegramLink.objects.create(user=user, chat_id=chat, linked_at=timezone.now())
        telegram.send_alerts()                                          # the first pass notes where to start
        log("kyc_submitted", client=self.amy)
        log("withdrawal_requested", client=self.amy, account=self.account, detail="100 USD via bank AE00SECRET")
        log("ticket_opened", client=self.amy, detail="#1 Help")
        for _ in range(6):
            self.client.post(reverse("login"), {"username": "amy@x.io", "password": "no"})
        telegram.send_alerts()
        got = {chat: "\n".join(bots.to("admin", chat)) for chat in people}
        self.assertIn("Withdrawal request", got["11"])
        self.assertIn("100 USD by bank", got["11"])
        self.assertNotIn("SECRET", "".join(got.values()))
        self.assertIn("waiting for review", got["22"])
        self.assertIn("login blocked", got["22"])
        self.assertIn("#1 Help", got["33"])
        self.assertNotIn("Withdrawal", got["33"] + got["22"] + got["44"])
        self.assertEqual(got["44"], "")
        self.assertEqual(telegram.send_alerts(), 0)
