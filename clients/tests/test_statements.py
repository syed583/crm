"""Daily, weekly and monthly statements: right figures, own accounts only, once, and never before they are switched on."""

import calendar
from datetime import date, datetime, timezone
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import statements
from clients.models import Client, StatementLog, TradingAccount
from clients.tests import make_owner
from mt5.manager_service import DealInfo, FakeManagerService, _FAKE_ACCOUNTS, _FAKE_POSITIONS
from mt5.models import MT5Group

NOW = datetime(2026, 3, 3, 5, 0, tzinfo=timezone.utc)      # a Tuesday


def deal(day, action, profit, entry=0, symbol="", ticket=1, commission=0.0):
    return DealInfo(ticket=ticket, time=calendar.timegm(datetime(*day, 12, 0).timetuple()), action=action, entry=entry, symbol=symbol,
                    volume_lots=1.0 if symbol else 0, price=1.1 if symbol else 0, profit=profit, swap=0, commission=commission, comment="")


@override_settings(CRM_MT5_FAKE="1")
class StatementTests(TestCase):
    def setUp(self):
        saved = (dict(_FAKE_ACCOUNTS), dict(_FAKE_POSITIONS))
        _FAKE_ACCOUNTS.clear(); _FAKE_POSITIONS.clear()

        def restore():
            _FAKE_ACCOUNTS.clear(); _FAKE_ACCOUNTS.update(saved[0]); _FAKE_POSITIONS.clear(); _FAKE_POSITIONS.update(saved[1])
        self.addCleanup(restore)
        clock = mock.patch.object(FakeManagerService, "server_time", lambda self: int(NOW.timestamp()))
        clock.start(); self.addCleanup(clock.stop)
        self.group = MT5Group.objects.create(name="real\\x", currency="USD")
        # balance now 1150: 1000 before 2 March, +200 profit -10 commission on 2 March, -40 withdrawn on 3 March (today)
        self.amy = self.person("amy@x.io", 777, 1150.0, deal((2026, 3, 2), 1, 200, entry=1, symbol="XAUUSD", ticket=1, commission=-10),
                               deal((2026, 3, 3), 2, -40, ticket=2))
        self.bob = self.person("bob@x.io", 666, 500.0, deal((2026, 2, 2), 2, 500, ticket=3))

    def person(self, email, login, balance, *deals):
        user = get_user_model().objects.create_user(email, password="p" * 12, email=email, first_name=email[:3].title())
        client = Client.objects.create(user=user, country="AE")
        TradingAccount.objects.create(client=client, login=login, group=self.group, kind="live", leverage=100, currency="USD", backend="fake")
        _FAKE_ACCOUNTS[login] = {"name": "n", "email": email, "group": "real\\x", "leverage": 100, "balance": balance, "credit": 0.0, "deals": list(deals)}
        return client

    def test_periods(self):
        self.assertEqual(statements.period("daily", date(2026, 3, 3)), (date(2026, 3, 2), date(2026, 3, 2)))
        self.assertEqual(statements.period("weekly", date(2026, 3, 3)), (date(2026, 2, 23), date(2026, 3, 1)))
        self.assertEqual(statements.period("monthly", date(2026, 3, 3)), (date(2026, 2, 1), date(2026, 2, 28)))

    def test_nothing_until_switched_on_and_no_past_periods(self):
        self.assertEqual(statements.send_due(), "switched off")
        statements.switch("daily", True, today=date(2026, 3, 3))     # switched on today: yesterday is not sent
        self.assertEqual(statements.send_due(), "0 sent")
        self.assertEqual(len(mail.outbox), 0)

    def test_daily_figures_once_and_quiet_days_skipped(self):
        statements.switch("daily", True, today=date(2026, 3, 1))
        self.assertEqual(statements.send_due(), "1 sent")
        self.assertEqual([m.to for m in mail.outbox], [["amy@x.io"]])              # Bob had a quiet day
        text = mail.outbox[0].body
        for expected in ("Account 777", "Balance at the start: 1,000.00 USD", "Trading result: 190.00", "Balance at the end: 1,190.00 USD",
                         "Buy 1.00 XAUUSD  result 190.00", "Now: balance 1,150.00"):
            self.assertIn(expected, text)
        self.assertNotIn("666", text + mail.outbox[0].alternatives[0][0])
        self.assertFalse(StatementLog.objects.get(client=self.bob).sent)
        self.assertEqual(statements.send_due(), "0 sent")

    def test_monthly_goes_to_everyone_unless_they_said_no(self):
        statements.switch("monthly", True, today=date(2026, 2, 1))
        self.amy.statement_monthly = False
        self.amy.save()
        statements.send_due()
        self.assertEqual([m.to for m in mail.outbox], [["bob@x.io"]])
        self.assertIn("Money added: 500.00", mail.outbox[0].body)

    def test_a_client_brought_in_from_mt5_gets_no_statement_until_they_have_accepted_the_terms(self):
        statements.switch("monthly", True, today=date(2026, 2, 1))
        self.bob.imported_from_mt5 = True
        self.bob.save()
        statements.send_due()
        self.assertEqual([m.to for m in mail.outbox], [["amy@x.io"]])
        self.bob.terms_accepted_at = NOW
        self.bob.save()
        statements.send_due()
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["amy@x.io", "bob@x.io"])

    def test_a_mail_server_failure_is_tried_again(self):
        statements.switch("daily", True, today=date(2026, 3, 1))
        with mock.patch("clients.statements.deliver", side_effect=OSError("down")):
            self.assertIn("not sent", statements.send_due())
        self.assertEqual(statements.send_due(), "1 sent")

    def test_owner_page_previews_and_samples_go_to_the_owner_only(self):
        owner = make_owner(get_user_model().objects.create_user("o", password="p" * 12, is_staff=True, email="boss@x.io"))
        self.client.force_login(owner)
        r = self.client.post(reverse("statement_settings"), {"action": "preview", "client": self.amy.pk, "kind": "daily"})
        self.assertContains(r, "Account 777")
        self.client.post(reverse("statement_settings"), {"action": "test", "client": self.amy.pk, "kind": "daily"})
        self.assertEqual([m.to for m in mail.outbox], [["boss@x.io"]])
        self.client.post(reverse("statement_settings"), {"action": "save", "weekly": "on", "hour": "99"})
        self.assertEqual((statements.enabled("weekly"), statements.enabled("daily")), (True, False))
        self.client.force_login(self.amy.user)
        self.assertNotEqual(self.client.get(reverse("statement_settings")).status_code, 200)
