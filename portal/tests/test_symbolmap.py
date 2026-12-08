"""Symbol mapping page, symbol families and the rebate grid."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.tests import make_owner
from ib.models import IBPlan, IBPlanRate, IBProfile
from mt5 import instruments
from mt5.manager_service import _FAKE_CONTRACTS
from portal.models import LPSnapshot, SymbolAlias


class FamilyTests(SimpleTestCase):
    def test_families_and_rebate_lots(self):
        for symbol, family in (("EURUSD.b", "forex"), ("XAUUSD_1kg.m", "gold"), ("GC_02", "gold"), ("XAGUSD.c", "silver"), ("SIE.de", "other"),
                               ("NQZ26.sc", "indices"), ("GNIFTY26Z.sn", "indices"), ("BTCUSDi", "crypto"), ("XTIUSD.r", "energy"), ("AAPL", "other"),
                               ("AAVEUSD.b", "crypto"), ("1000PEPEUSD.sc", "crypto"), ("USOUSD.c", "energy"), ("U30USD", "indices"), ("XPTUSD", "other"), ("USDSGD", "forex")):
            self.assertEqual(instruments.category(symbol), family, symbol)
        standard = {"EURUSD": 100000.0, "XAUUSD": 100.0, "XRPUSD": 10000.0}
        self.assertEqual(instruments.rebate_lots("EURUSD.cnt", 100, 1000.0, standard), 1.0)      # cent lots earn 1/100
        self.assertEqual(instruments.rebate_lots("XRPUSD.b", 2, 1.0, standard), 2)               # crypto lots are not shrunk


@override_settings(CRM_MT5_FAKE="1")
class PageTests(TestCase):
    def setUp(self):
        saved, overrides = dict(_FAKE_CONTRACTS), instruments.OVERRIDES
        _FAKE_CONTRACTS.clear()
        _FAKE_CONTRACTS.update({"XAUUSD.b": 100.0, "EURUSD.b": 100000.0})
        self.addCleanup(lambda: (_FAKE_CONTRACTS.clear(), _FAKE_CONTRACTS.update(saved), setattr(instruments, "OVERRIDES", overrides)))
        self.owner = make_owner(get_user_model().objects.create_user("o", password="p" * 12, is_staff=True))
        self.client.force_login(self.owner)

    def test_mapping_page_and_correction(self):
        LPSnapshot.objects.create(lp_name="Prime", symbols={"XAUUSD.r": 100.0, "GOLD": 100.0})
        page = self.client.get(reverse("symbol_mapping"))
        for text in ("XAUUSD.r", "XAUUSD.b", "not on your server", "Prime"):
            self.assertContains(page, text)
        self.client.post(reverse("symbol_mapping"), {"symbol": "GOLD", "instrument": "xauusd"})
        page = self.client.get(reverse("symbol_mapping"))
        self.assertNotContains(page, "not on your server")
        self.assertEqual(instruments.instrument("GOLD"), "XAUUSD")
        self.client.post(reverse("symbol_mapping"), {"action": "remove", "id": SymbolAlias.objects.get().pk})
        self.assertContains(self.client.get(reverse("symbol_mapping")), "not on your server")

    def test_every_offered_symbol_is_matched(self):
        _FAKE_CONTRACTS.update({"AAP": 100.0, "NIY225Z26.sf": 1.0, "SIZ26.m": 5000.0, "FTSE100Z26": 1.0})
        LPSnapshot.objects.create(lp_name="Prime", offered={"AAPUS.b": 1.0, "NIY225.Z26": 1.0, "SI26Z.gy": 5000.0, "FTSE100.Z26": 1.0, "ZZZZ.b": 1.0})
        page = self.client.get(reverse("symbol_mapping"))
        for text in ("AAPUS.b", "NIY225.Z26", "SI26Z.gy", "FTSE100.Z26"):
            self.assertContains(page, text)
        self.assertContains(page, "<b>Prime</b> 4")
        self.assertNotContains(page, "ZZZZ")             # offered but not ours and never traded: not worth a line
        self.assertNotContains(page, "not on your server")
        self.assertNotContains(self.client.get(reverse("symbol_mapping") + "?type=silver"), "AAPUS.b")

    def test_rebate_grid(self):
        self.client.post(reverse("ib_rebates"), {"new_name": "Gold partner", "new_rate": "5"})
        plan = IBPlan.objects.get()
        self.client.post(reverse("ib_rebates"), {f"other_{plan.pk}": "5", f"gold_{plan.pk}": "12", f"forex_{plan.pk}": "7", f"crypto_{plan.pk}": "x"})
        IBPlanRate.objects.create(plan=plan, symbol_mask="XAUUSD.b", per_lot=Decimal("15"))
        user = get_user_model().objects.create_user("p@x.io", password="p" * 12)
        ib = IBProfile.objects.create(client=Client.objects.create(user=user, country="AE"), code="P1", plan=IBPlan.objects.get(), status="active")
        self.assertEqual([ib.rate_for(s) for s in ("XAUUSD.b", "XAUUSD.m", "EURUSD", "BTCUSD")], [15, 12, 7, 5])
        self.client.post(reverse("ib_rebates"), {f"other_{plan.pk}": "4", f"gold_{plan.pk}": ""})
        self.assertFalse(IBPlanRate.objects.filter(symbol_mask="@gold").exists())
        self.assertContains(self.client.get(reverse("ib_rebates")), "Gold partner")
