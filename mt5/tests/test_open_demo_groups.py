"""open_demo_groups opens a demo group for new accounts (CRM only, preview first), so a new client can open a demo account."""

from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from mt5.importer import import_groups
from mt5.models import GroupMapping, LeverageOption, MT5Group, ProductTier
from mt5.tests.test_importer import SAMPLE


def run(*args):
    out = StringIO()
    call_command("open_demo_groups", *args, stdout=out)
    return out.getvalue()


@override_settings(CRM_MT5_FAKE="1")
class OpenDemoGroupsTests(TestCase):
    def setUp(self):
        import_groups(SAMPLE, "json")
        LeverageOption.objects.create(value=100)
        self.std = ProductTier.objects.create(name="Standard STG")
        self.pro = ProductTier.objects.create(name="Pro STG")
        names = [g["name"] for g in SAMPLE["groups"]]
        GroupMapping.objects.filter(group__name=names[0]).update(kind="live", product=self.std, open_for_new_accounts=True)
        self.demo_std = GroupMapping.objects.get(group__name=names[1])
        GroupMapping.objects.filter(pk=self.demo_std.pk).update(kind="demo", product=self.std, open_for_new_accounts=False)
        # a bigger demo group of another product: not chosen, because no live group of that product is open
        g = MT5Group.objects.create(name="demo\\pro-big", currency="USD", account_count=50, present_in_last_import=True)
        self.demo_pro = GroupMapping.objects.create(group=g, kind="demo", product=self.pro)

    def test_preview_changes_nothing_and_apply_opens_the_matching_demo_group(self):
        out = run()
        self.assertIn("Would open: demo\\standard | product Standard STG", out)
        self.assertIn("PREVIEW", out)
        self.assertFalse(GroupMapping.objects.filter(kind="demo", open_for_new_accounts=True).exists())
        out = run("--apply")
        self.assertIn("Opened 1 demo group(s)", out)
        self.assertEqual(list(GroupMapping.objects.filter(kind="demo", open_for_new_accounts=True)), [self.demo_std])
        self.assertIn("Nothing to do", run("--apply"))                     # running it again changes nothing

    def test_a_named_group_and_a_wrong_name(self):
        run("--group", "demo\\pro-big", "--apply")
        self.demo_pro.refresh_from_db()
        self.assertTrue(self.demo_pro.open_for_new_accounts)
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            run("--group", "real\\B\\Std\\STG-A")

    def test_a_new_client_can_open_a_demo_account_after_it(self):
        u = get_user_model().objects.create_user("newbie", password="p" * 12, email="n@x.io")
        Client.objects.create(user=u, country="AE")
        self.client.force_login(u)
        self.assertContains(self.client.get(reverse("client_open_account", args=["demo"])), "No demo account type is available")
        run("--apply")
        r = self.client.get(reverse("client_open_account", args=["demo"]))
        self.assertNotContains(r, "No demo account type is available")
        self.assertContains(r, "Standard STG")
