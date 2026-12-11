"""The admin client page: clear facts, account manager, Verified sales stage, and accounts with one main action."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client, TradingAccount
from clients.services import review_kyc
from clients.tests import make_owner
from core.models import ensure_roles
from mt5.models import MT5Group
from sales.models import Lead, Stage

User = get_user_model()


def staff(name, role):
    ensure_roles()
    u = User.objects.create_user(name, password="s" * 12, is_staff=True, first_name=name.title())
    u.groups.add(Group.objects.get(name=role))
    return u


@override_settings(CRM_REQUIRE_2FA=False, CRM_MT5_FAKE="1")
class ClientPageTests(TestCase):
    def setUp(self):
        self.owner = make_owner(User.objects.create_user("boss", password="s" * 12, is_staff=True, first_name="Boss"))
        u = User.objects.create_user("yash", password="p" * 12, email="y@x.io", first_name="Yash", last_name="M")
        self.c = Client.objects.create(user=u, country="India", phone="+911234", national_currency="USD", kyc_status="pending")
        group = MT5Group.objects.create(name="real\\x", currency="USD")
        TradingAccount.objects.create(client=self.c, login=410058, group=group, kind="live", leverage=100, backend="fake",
                                      last_balance=0.0, last_equity=10.0, last_credit=10.0)

    def test_the_header_reads_plainly(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("staff_client_detail", args=[self.c.pk]))
        for text in ("Account manager", "not set", "Currency", "Identity (KYC): Pending", "Add / remove money or credit", "credit 10.00 included",
                     "LIVE &middot; real money"):
            self.assertContains(r, text)
        self.assertNotContains(r, "USD + USD")
        self.assertNotContains(r, "&#9993;")                               # no emoji icons that Windows shows as blobs

    def test_super_admin_and_admin_can_set_the_account_manager_sales_cannot(self):
        rita = staff("rita", "Sales")
        self.client.force_login(self.owner)
        self.client.post(reverse("staff_client_detail", args=[self.c.pk]), {"action": "set_manager", "manager": rita.pk})
        self.c.refresh_from_db()
        self.assertEqual(self.c.owner, rita)
        self.assertTrue(AuditLog.objects.filter(action="client_manager_changed", client=self.c).exists())
        admin = staff("ada", "Admin")
        self.client.force_login(admin)
        self.client.post(reverse("staff_client_detail", args=[self.c.pk]), {"action": "set_manager", "manager": ""})
        self.c.refresh_from_db()
        self.assertIsNone(self.c.owner)
        self.client.force_login(rita)
        self.client.post(reverse("staff_client_detail", args=[self.c.pk]), {"action": "set_manager", "manager": rita.pk})
        self.c.refresh_from_db()
        self.assertIsNone(self.c.owner)                                    # Sales cannot change it

    def test_an_approved_client_moves_to_the_verified_stage(self):
        for i, name in enumerate(("New", "Contacted", "Qualified", "KYC pending", "Funded", "Active")):   # an older pipeline, without Verified
            Stage.objects.create(name=name, sort_order=i)
        kyc = Stage.objects.get(name="KYC pending")
        lead = Lead.objects.create(first_name="Yash", stage=kyc, client=self.c)
        other = User.objects.create_user("zed", password="p" * 12, email="z@x.io")
        approved_before = Client.objects.create(user=other, country="India", kyc_status="approved")
        old_lead = Lead.objects.create(first_name="Zed", stage=kyc, client=approved_before)
        self.client.force_login(self.owner)
        self.client.get(reverse("staff_client_detail", args=[self.c.pk]))   # the page adds the stage once
        names = list(Stage.objects.order_by("sort_order").values_list("name", flat=True))
        self.assertEqual(names, ["New", "Contacted", "Qualified", "KYC pending", "Verified", "Funded", "Active"])
        old_lead.refresh_from_db(); lead.refresh_from_db()
        self.assertEqual((old_lead.stage.name, lead.stage.name), ("Verified", "KYC pending"))   # only the approved one moved
        review_kyc(self.c, approve=True, reviewer=self.owner)
        lead.refresh_from_db()
        self.assertEqual(lead.stage.name, "Verified")
        r = self.client.get(reverse("staff_client_detail", args=[self.c.pk]))
        self.assertContains(r, "Sales stage")
        self.assertContains(r, ">Verified</a>")


@override_settings(CRM_REQUIRE_2FA=False, CRM_MT5_FAKE="1")
class StaffOpensInAnyGroupTests(TestCase):
    """Staff may open an account in any live group on the server; clients only in the groups open to them."""

    def setUp(self):
        from mt5.importer import import_groups
        from mt5.models import GroupMapping, LeverageOption
        from mt5.tests.test_importer import SAMPLE
        import_groups(SAMPLE, "json")
        self.lev = LeverageOption.objects.create(value=100)
        names = [g["name"] for g in SAMPLE["groups"]]
        self.open_group = GroupMapping.objects.get(group__name=names[0])
        self.closed_group = GroupMapping.objects.get(group__name=names[3])
        GroupMapping.objects.filter(pk=self.open_group.pk).update(kind="live", open_for_new_accounts=True)
        GroupMapping.objects.filter(pk=self.closed_group.pk).update(kind="live", open_for_new_accounts=False)
        self.owner = make_owner(User.objects.create_user("boss", password="s" * 12, is_staff=True))
        u = User.objects.create_user("vik", password="p" * 12, email="v@x.io", first_name="Vik")
        self.c = Client.objects.create(user=u, country="India", kyc_status="approved")

    def test_staff_see_every_live_group_and_open_in_a_closed_one(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("staff_client_detail", args=[self.c.pk]))
        choices = [m.pk for m in r.context["live_form"].fields["mapping"].queryset]
        self.assertEqual(choices, [self.open_group.pk, self.closed_group.pk])          # the client-open group first
        self.assertContains(r, "(open to clients)")
        self.assertContains(r, self.closed_group.group.name)
        self.client.post(reverse("staff_client_detail", args=[self.c.pk]),
                         {"action": "open_live", "live-mapping": self.closed_group.pk, "live-leverage": self.lev.pk})
        acc = TradingAccount.objects.get(client=self.c)
        self.assertEqual(acc.group, self.closed_group.group)

    def test_clients_still_only_see_the_open_groups(self):
        from clients.forms import OpenAccountForm
        from clients.services import AccountRuleError, open_account
        form = OpenAccountForm(kind="live")
        self.assertEqual([m.pk for m in form.fields["mapping"].queryset], [self.open_group.pk])
        with self.assertRaisesMessage(AccountRuleError, "not open for new accounts"):
            open_account(self.c, self.closed_group, self.lev, "live")
