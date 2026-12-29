"""How big a copied trade is: by equity (with a risk %), fixed lot or a multiplier; small accounts next to big ones; commission only on profit."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients.services import AccountRuleError
from trading.copier import _follower_lots
from trading.models import Subscription
from trading.services import follow
from trading.tests.test_copy_terms import CopyTermsTests


def sub(**kw):
    return Subscription(**{"mode": "equity", "ratio": Decimal("1"), "max_lot": Decimal("5"), "risk_pct": Decimal("100"), "fixed_lot": Decimal("0.01"), "min_lot_floor": False, **kw})


class LotSizeTests(SimpleTestCase):
    """The trader has 100,000 and the follower 500."""

    def test_by_equity(self):
        self.assertEqual(_follower_lots(sub(), 10, 100000, 500), 0.05)
        self.assertEqual(_follower_lots(sub(), 0.5, 100000, 500), 0.0)        # 0.0025 lot: below the smallest trade, skipped

    def test_small_account_can_copy_the_smallest_trade(self):
        self.assertEqual(_follower_lots(sub(min_lot_floor=True), 0.5, 100000, 500), 0.01)
        self.assertEqual(_follower_lots(sub(min_lot_floor=True), 10, 100000, 500), 0.05)       # the floor changes nothing when the size is fine
        self.assertEqual(_follower_lots(sub(min_lot_floor=True), 0.5, 0, 500), 0.0)              # no trader equity: nothing to copy from

    def test_risk_percent_scales_the_size(self):
        self.assertEqual(_follower_lots(sub(risk_pct=Decimal("50")), 10, 100000, 500), 0.03)   # half of 0.05 (rounded to 2 places)
        self.assertEqual(_follower_lots(sub(risk_pct=Decimal("200")), 10, 100000, 500), 0.10)

    def test_fixed_lot_ignores_the_trader_size(self):
        s = sub(mode="fixed", fixed_lot=Decimal("0.02"))
        self.assertEqual((_follower_lots(s, 0.5, 100000, 500), _follower_lots(s, 50, 100000, 500)), (0.02, 0.02))

    def test_multiplier_and_max_lot(self):
        self.assertEqual(_follower_lots(sub(mode="ratio", ratio=Decimal("0.01")), 10, 100000, 500), 0.10)
        self.assertEqual(_follower_lots(sub(mode="ratio", ratio=Decimal("1"), max_lot=Decimal("2")), 10, 100000, 500), 2.0)
        self.assertEqual(_follower_lots(sub(mode="fixed", fixed_lot=Decimal("1"), max_lot=Decimal("0.5")), 10, 100000, 500), 0.5)


@override_settings(CRM_MT5_FAKE="1")
class FollowChoicesTests(CopyTermsTests):
    """Choices are checked, saved and shown; a trader can lower, not raise, the commission."""

    def test_bad_choices_are_refused(self):
        base = dict(ratio=Decimal("1"), max_lot=Decimal("5"))
        for kw in ({"mode": "nonsense"}, {"mode": "fixed", "fixed_lot": Decimal("0")}, {"mode": "fixed", "fixed_lot": Decimal("9")},
                   {"mode": "equity", "risk_pct": Decimal("0")}, {"mode": "equity", "risk_pct": Decimal("900")}, {"mode": "ratio", "ratio": Decimal("0")},
                   {"mode": "equity", "max_drawdown_pct": Decimal("150")}):
            with self.assertRaises(AccountRuleError, msg=str(kw)):
                follow(self.s, self.f1, self.f1.acc, **{**base, **kw})

    def test_choices_are_saved(self):
        self.s.max_followers = 0
        self.s.save()
        sub_ = follow(self.s, self.f1, self.f1.acc, mode="fixed", ratio=Decimal("1"), max_lot=Decimal("1"), fixed_lot=Decimal("0.03"), min_lot_floor=True)
        sub_.refresh_from_db()
        self.assertEqual((sub_.mode, sub_.fixed_lot, sub_.min_lot_floor), ("fixed", Decimal("0.03"), True))

    def test_follow_form_sends_the_choices(self):
        self.s.max_followers = 0
        self.s.public = True
        self.s.save()
        self.client.force_login(self.f1.user)
        self.client.post(reverse("client_strategies"), {"action": "follow", "strategy_id": self.s.pk, "account_id": self.f1.acc.pk, "mode": "equity", "risk_pct": "50",
                                                        "min_lot_floor": "on", "max_lot": "2", "max_drawdown": "20"})
        got = Subscription.objects.get(account=self.f1.acc)
        self.assertEqual((got.mode, got.risk_pct, got.min_lot_floor, got.max_lot), ("equity", Decimal("50"), True, Decimal("2")))
        page = self.client.get(reverse("client_strategies"))
        self.assertContains(page, "By equity, risk 50%, at least 0.01 lot")

    def test_trader_can_lower_but_not_raise_the_commission(self):
        self.s.max_followers = 0
        self.s.save()
        follow(self.s, self.f1, self.f1.acc, mode="equity", ratio=Decimal("1"), max_lot=Decimal("5"))
        self.client.force_login(self.master.user)
        self.client.post(reverse("client_strategies"), {"action": "lower_fee", "strategy_id": self.s.pk, "fee": "10"})
        self.s.refresh_from_db()
        self.assertEqual(self.s.performance_fee_pct, Decimal("10.00"))
        self.client.post(reverse("client_strategies"), {"action": "lower_fee", "strategy_id": self.s.pk, "fee": "40"})
        self.s.refresh_from_db()
        self.assertEqual(self.s.performance_fee_pct, Decimal("10.00"))          # raising is for the broker, with the followers told
        self.client.force_login(self.f2.user)
        self.client.post(reverse("client_strategies"), {"action": "lower_fee", "strategy_id": self.s.pk, "fee": "1"})   # someone else's strategy
        self.s.refresh_from_db()
        self.assertEqual(self.s.performance_fee_pct, Decimal("10.00"))
