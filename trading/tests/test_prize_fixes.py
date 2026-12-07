"""Review fixes: prize payments retry after a failure and never run on a failed MT5 read."""

from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from clients.models import Client, Transaction
from clients.services import open_account, staff_post_transaction
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import ManagerServiceError, _FAKE_ACCOUNTS
from mt5.models import GroupMapping, LeverageOption
from mt5.tests.test_importer import SAMPLE
from trading import services as ts
from trading.models import Contest


@override_settings(CRM_MT5_FAKE="1")
class PrizeFixTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        self.m = GroupMapping.objects.get(group__name=SAMPLE["groups"][0]["name"])
        self.m.kind, self.m.open_for_new_accounts = "live", True
        self.m.save()
        self.staff = make_owner(get_user_model().objects.create_user("staff", password="s" * 12, is_staff=True))
        self.a, self.b = (self._client(n) for n in ("ann", "ben"))
        self.contest = Contest.objects.create(name="Cup", starts_at=timezone.now() - timezone.timedelta(days=1), ends_at=timezone.now() + timezone.timedelta(days=1),
                                              status="open", prize_amounts="100,40")
        ts.join_contest(self.contest, self.a, self.a.acc)
        ts.join_contest(self.contest, self.b, self.b.acc)
        _FAKE_ACCOUNTS[self.a.acc.login]["balance"] += 100
        _FAKE_ACCOUNTS[self.b.acc.login]["balance"] += 50

    def _client(self, name):
        u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io")
        c = Client.objects.create(user=u, country="AE", kyc_status="approved", reward_to="mt5")
        acc, _ = open_account(c, self.m, self.lev, "live", actor=self.staff)
        staff_post_transaction(acc, "deposit", Decimal("1000"), method="bank", reference="", note="", actor=self.staff)
        c.acc = acc
        return c

    def _finish(self):
        self.contest.ends_at = timezone.now() - timezone.timedelta(minutes=1)
        self.contest.save(update_fields=["ends_at"])

    def test_failed_prize_is_retried_and_paid_once(self):
        self._finish()
        real_post = ts.staff_post_transaction

        def flaky(account, type_, amount, **kw):
            if account == self.b.acc:
                raise ManagerServiceError("MT5 timeout")
            return real_post(account, type_, amount, **kw)

        with mock.patch.object(ts, "staff_post_transaction", side_effect=flaky):
            ts.refresh_contest(self.contest)
        self.contest.refresh_from_db()
        ea, eb = self.contest.entries.get(client=self.a), self.contest.entries.get(client=self.b)
        self.assertEqual((self.contest.status, ea.prize_amount, eb.prize_amount), ("finished", Decimal("100"), None))
        self.assertIsNone(self.contest.prizes_paid_at)                     # not marked paid while a winner is unpaid
        # the next refresh pays only the missing prize
        ts.refresh_contest(self.contest)
        self.contest.refresh_from_db()
        eb.refresh_from_db()
        self.assertEqual(eb.prize_amount, Decimal("40"))
        self.assertIsNotNone(self.contest.prizes_paid_at)
        self.assertEqual(Transaction.objects.filter(reference=f"contest {self.contest.pk} prize", account=self.a.acc).count(), 1)
        self.assertEqual(ts.pay_prizes(self.contest), [])

    def test_no_prizes_on_failed_mt5_read(self):
        self._finish()
        with mock.patch.object(ts, "get_manager_service", side_effect=ManagerServiceError("server down")):
            ts.refresh_contest(self.contest)
        self.contest.refresh_from_db()
        self.assertEqual(self.contest.status, "finished")
        self.assertIsNone(self.contest.prizes_paid_at)
        self.assertFalse(self.contest.entries.filter(prize_tx__isnull=False).exists())
        ts.refresh_contest(self.contest)                                    # MT5 back: paid now, on fresh figures
        self.contest.refresh_from_db()
        self.assertIsNotNone(self.contest.prizes_paid_at)
        self.assertEqual(self.contest.entries.get(client=self.a).prize_amount, Decimal("100"))
