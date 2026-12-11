"""Staff notifications: the bell's unread count and the Notifications page, limited by role and access, without payment references."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client, log
from core import notifications as nt
from core.models import StaffAccess, ensure_roles

User = get_user_model()


def staff(name, *roles):
    ensure_roles()
    u = User.objects.create_user(name, password="s" * 12, is_staff=True, first_name=name.title())
    for r in roles:
        u.groups.add(Group.objects.get(name=r))
    return u


@override_settings(CRM_MT5_FAKE="1")
class NotificationTests(TestCase):
    def setUp(self):
        self.owner = staff("owner", "Owner")
        self.sales = staff("sally", "Sales")
        self.finance = staff("fin", "Finance")
        c_user = User.objects.create_user("cli", password="p" * 12, first_name="Cara", last_name="Lee", email="c@x.io")
        self.c = Client.objects.create(user=c_user, country="AE")
        log("client_registered", client=self.c)
        log("deposit_requested", client=self.c, detail="100 USD via bank SECRETREF123")

    def test_each_person_sees_only_their_events(self):
        self.assertEqual(nt.unread_count(self.owner), 2)
        self.assertEqual(nt.unread_count(self.sales), 1)              # the registration, not the deposit
        self.assertEqual(nt.unread_count(self.finance), 1)            # the deposit, not the registration
        StaffAccess.objects.create(user=self.finance, limits={"money": "none"})
        self.assertEqual(nt.unread_count(self.finance), 0)            # the Owner hid money from this person

    def test_opening_the_page_reads_them_and_new_events_count_again(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("notifications"))
        self.assertContains(r, "New registration")
        self.assertContains(r, "Deposit request")
        self.assertContains(r, "Cara Lee")
        self.assertNotContains(r, "SECRETREF123")                      # never the payment reference
        self.assertEqual([x["new"] for x in r.context["rows"]], [True, True])
        self.assertEqual(nt.unread_count(self.owner), 0)
        self.assertEqual(self.client.get(reverse("notifications_count")).json(), {"unread": 0})
        log("ticket_opened", client=self.c, detail="cannot log in")
        self.assertEqual(self.client.get(reverse("notifications_count")).json(), {"unread": 1})
        r = self.client.get(reverse("notifications"))
        self.assertEqual([x["new"] for x in r.context["rows"]], [True, False, False])

    def test_the_bell_shows_the_count_and_mark_all_read(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, 'id="notif-badge"')
        self.assertEqual(r.context["notif_unread"], 2)
        self.client.post(reverse("notifications"), {"read": "all"})
        self.assertEqual(nt.unread_count(self.owner), 0)

    def test_filter_by_type_and_extra_events(self):
        log("account_created", client=self.c, detail="live account 5001 in real\\X at 1:100 (live)")
        self.client.force_login(self.owner)
        r = self.client.get(reverse("notifications"), {"type": "money"})
        self.assertEqual([x["title"] for x in r.context["rows"]], ["Deposit request"])
        r = self.client.get(reverse("notifications"), {"type": "clients"})
        self.assertEqual([x["title"] for x in r.context["rows"]], ["New trading account opened", "New registration"])
        self.assertEqual(r.context["rows"][0]["link"], reverse("staff_client_detail", args=[self.c.pk]))

    def test_clients_and_old_events_outside_the_first_week(self):
        from django.utils import timezone
        AuditLog.objects.update(at=timezone.now() - timezone.timedelta(days=30))
        self.assertEqual(nt.unread_count(self.owner), 0)               # someone who never looked: only the last week counts
        self.client.force_login(self.c.user)
        self.assertNotEqual(self.client.get(reverse("notifications")).status_code, 200)
        self.assertNotEqual(self.client.get(reverse("notifications_count")).status_code, 200)

    def test_the_bell_count_is_cheap(self):
        nt.unread_count(self.owner)
        with self.assertNumQueries(4):
            nt.unread_count(self.owner)
