"""Live accounts take their number from the live series; demo accounts keep MT5's automatic numbers."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from clients import login_series
from clients.models import AuditLog, Client, TradingAccount
from clients.services import open_account
from mt5 import manager_service as ms
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE

SERIES = dict(CRM_MT5_LIVE_LOGIN_FROM="8000000", CRM_MT5_LIVE_LOGIN_TO="8000004")


@override_settings(CRM_MT5_FAKE="1")
class LoginSeriesTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        names = [g["name"] for g in SAMPLE["groups"]]
        GroupMapping.objects.filter(group__name=names[0]).update(kind="live", open_for_new_accounts=True)
        GroupMapping.objects.filter(group__name=names[1]).update(kind="demo", open_for_new_accounts=True)
        self.live = GroupMapping.objects.get(group__name=names[0])
        self.demo = GroupMapping.objects.get(group__name=names[1])
        u = get_user_model().objects.create_user("lena", password="p" * 12, email="l@x.io", first_name="Lena")
        self.c = Client.objects.create(user=u, country="AE", kyc_status="approved")
        before = set(ms._FAKE_ACCOUNTS)
        next_login = ms._FAKE_NEXT_LOGIN[0]
        self.addCleanup(lambda: [ms._FAKE_ACCOUNTS.pop(k) for k in set(ms._FAKE_ACCOUNTS) - before])
        self.addCleanup(ms._FAKE_NEXT_LOGIN.__setitem__, 0, next_login)

    def open(self, kind):
        return open_account(self.c, self.live if kind == "live" else self.demo, self.lev, kind)[0]

    def test_without_a_series_mt5_numbers_every_account_as_before(self):
        self.assertIsNone(login_series.live_series())
        a = self.open("live")
        self.assertFalse(8000000 <= a.login <= 8000004)

    @override_settings(**SERIES)
    def test_live_accounts_take_the_series_and_demo_accounts_do_not(self):
        first, second, demo = self.open("live"), self.open("live"), self.open("demo")
        self.assertEqual((first.login, second.login), (8000000, 8000001))
        self.assertFalse(8000000 <= demo.login <= 8000004)                  # demo: MT5's own automatic number
        self.assertEqual(ms._FAKE_ACCOUNTS[8000000]["group"], self.live.group.name)
        self.assertFalse(AuditLog.objects.filter(action__in=["live_login_not_in_series", "demo_login_in_live_series"]).exists())

    @override_settings(**SERIES)
    def test_numbers_already_on_mt5_are_skipped(self):
        ms._FAKE_ACCOUNTS[8000000] = {"name": "Opened by hand", "email": "", "group": "x", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []}
        self.assertEqual(self.open("live").login, 8000001)

    @override_settings(**SERIES)
    def test_a_number_taken_in_the_meantime_moves_on_to_the_next(self):
        ms._FAKE_ACCOUNTS[8000000] = {"name": "Just taken", "email": "", "group": "x", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []}
        real = ms.FakeManagerService.user_info
        seen = []

        def first_look_misses(svc, login):
            seen.append(login)
            return None if seen.count(login) == 1 else real(svc, login)      # looked free, then MT5 refuses it
        with mock.patch.object(ms.FakeManagerService, "user_info", first_look_misses):
            self.assertEqual(self.open("live").login, 8000001)

    @override_settings(**SERIES)
    def test_a_full_series_opens_nothing(self):
        for n in range(8000000, 8000005):
            ms._FAKE_ACCOUNTS[n] = {"name": "x", "email": "", "group": "x", "leverage": 100, "balance": 0.0, "credit": 0.0, "deals": []}
        with self.assertRaises(login_series.SeriesFull):
            self.open("live")
        self.assertFalse(TradingAccount.objects.filter(kind="live").exists())

    @override_settings(**SERIES)
    def test_a_demo_number_inside_the_live_series_is_reported_to_the_owner(self):
        ms._FAKE_NEXT_LOGIN[0] = 8000003                                     # MT5's automatic range reached the live series
        demo = self.open("demo")
        self.assertEqual(demo.login, 8000003)
        e = AuditLog.objects.get(action="demo_login_in_live_series")
        self.assertIn("8000003", e.detail)
        from core.notifications import EXTRA_EVENTS
        self.assertIn("demo_login_in_live_series", EXTRA_EVENTS)
        self.assertEqual(self.open("live").login, 8000000)                  # live still starts at the beginning of the series

    def test_wrong_settings_are_ignored(self):
        for first, last in (("9", "1"), ("abc", "100"), ("", "100"), ("0", "0")):
            with override_settings(CRM_MT5_LIVE_LOGIN_FROM=first, CRM_MT5_LIVE_LOGIN_TO=last):
                self.assertIsNone(login_series.live_series(), (first, last))
