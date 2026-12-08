"""The Owner's per-person limits take access away: hidden means closed, look only means nothing can be changed."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import resolve, reverse

from clients.models import Client
from clients.tests import make_owner
from core import access
from core.models import StaffAccess
from core.tests.test_access import PASSWORD, staff
from sales.models import Lead


class LimitTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))
        self.person = staff("Compliance")
        user = get_user_model().objects.create_user("amy@x.io", password=PASSWORD, email="amy@x.io", first_name="Amy")
        self.amy = Client.objects.create(user=user, country="AE")

    def limit(self, **areas):
        self.client.force_login(self.owner)
        self.client.post(reverse("staff_users"), {"action": "limits", "user_id": self.person.pk, **{f"area_{k}": v for k, v in areas.items()}})
        self.client.force_login(self.person)

    def test_hidden_is_closed_and_leaves_the_menu(self):
        self.limit(sales="none", clients="full")
        self.assertRedirects(self.client.get(reverse("leads")), reverse("dashboard"), fetch_redirect_response=False)
        menu = self.client.get(reverse("staff_clients"))
        self.assertNotContains(menu, "Leads &amp; pipeline")
        self.assertContains(menu, "KYC queue")
        self.assertEqual(StaffAccess.objects.get(user=self.person).limits, {"sales": "none"})

    def test_look_only_shows_but_changes_nothing(self):
        self.limit(sales="view", kyc="view", clients="view")
        self.assertEqual(self.client.get(reverse("leads")).status_code, 200)
        self.client.post(reverse("lead_new"), {"first_name": "New", "email": "n@x.io"})
        self.assertFalse(Lead.objects.filter(email="n@x.io").exists())
        self.assertFalse(access.allowed(self.person, "kyc"))                 # may not approve
        self.assertTrue(access.allowed(self.person, "documents"))            # may still read
        self.assertFalse(access.allowed(self.person, "open_account"))
        self.client.post(reverse("staff_client_detail", args=[self.amy.pk]), {"action": "review_kyc", "kyc-decision": "approve"})
        self.amy.refresh_from_db()
        self.assertEqual(self.amy.kyc_status, "not_started")

    def test_owner_is_never_limited_and_only_owner_sets_limits(self):
        StaffAccess.objects.create(user=self.owner, limits={"sales": "none"})
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("leads")).status_code, 200)
        self.client.force_login(self.person)
        self.client.post(reverse("staff_users"), {"action": "limits", "user_id": self.person.pk, "area_sales": "none"})
        self.assertFalse(StaffAccess.objects.filter(user=self.person).exists())

    def test_every_listed_page_exists(self):
        from django.urls import get_resolver
        names = set()

        def walk(patterns):
            for p in patterns:
                walk(p.url_patterns) if hasattr(p, "url_patterns") else names.add(p.name)
        walk(get_resolver().url_patterns)
        self.assertEqual(sorted(set(access.AREA_OF_PAGE) - names), [])
