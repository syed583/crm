"""Each group has a page with its symbols and accounts from MT5; the group list can be searched by user."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS, _FAKE_SYMBOLS
from mt5.models import GroupMapping
from mt5.tests.test_importer import SAMPLE


@override_settings(CRM_MT5_FAKE="1")
class GroupDetailTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()                 # the MT5 user list is cached for a minute; another test's list must not be reused
        import_groups(SAMPLE, "json")
        self.name = SAMPLE["groups"][0]["name"]
        self.m = GroupMapping.objects.get(group__name=self.name)
        _FAKE_SYMBOLS[self.name] = {"EURUSD": (100000.0, "USD"), "XAUUSD": (100.0, "USD")}
        _FAKE_ACCOUNTS[772001] = {"name": "Priya Sharma", "email": "priya@x.io", "group": self.name, "leverage": 200, "balance": 1500.0, "credit": 0.0, "deals": []}
        _FAKE_ACCOUNTS[772002] = {"name": "Omar Ali", "email": "omar@x.io", "group": SAMPLE["groups"][1]["name"], "leverage": 100, "balance": 10.0, "credit": 0.0, "deals": []}
        self.addCleanup(_FAKE_SYMBOLS.pop, self.name, None)
        self.addCleanup(_FAKE_ACCOUNTS.pop, 772001, None)
        self.addCleanup(_FAKE_ACCOUNTS.pop, 772002, None)
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True)))

    def test_the_group_page_shows_its_symbols_and_accounts_and_searches_them(self):
        r = self.client.get(reverse("group_detail", args=[self.m.pk]))
        for text in ("EURUSD", "XAUUSD", "Priya Sharma", "772001", "1500.00", "1:200"):
            self.assertContains(r, text)
        self.assertNotContains(r, "Omar Ali")                                    # another group's account
        r = self.client.get(reverse("group_detail", args=[self.m.pk]), {"q": "nobody"})
        self.assertContains(r, 'No account matches "nobody"')
        self.assertContains(self.client.get(reverse("group_mapping")), reverse("group_detail", args=[self.m.pk]))

    def test_search_the_group_list_by_user_name_login_or_email(self):
        for q in ("priya", "772001", "priya@x.io"):
            r = self.client.get(reverse("group_mapping"), {"user": q})
            self.assertContains(r, "Priya Sharma")
            self.assertContains(r, reverse("group_detail", args=[self.m.pk]))
            self.assertEqual([g.name for _, g in r.context["rows"]], [self.name])   # only the group the user is in
        r = self.client.get(reverse("group_mapping"), {"q": "demo"})
        self.assertTrue(all("demo" in g.name.lower() for _, g in r.context["rows"]))
