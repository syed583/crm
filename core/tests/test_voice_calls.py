"""Voice calls inside the CRM: who may call, the client's call address, the caller name, the audit log and the pages that carry the scripts."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import AuditLog, Client
from clients.tests import make_owner
from core import calls
from core.models import Setting, ensure_roles, StaffAccess

PEERJS = "https://unpkg.com/peerjs@1.5.4/dist/peerjs.min.js"


def make_staff(name, role):
    ensure_roles()
    u = get_user_model().objects.create_user(name, password="p" * 12, is_staff=True)
    u.groups.add(Group.objects.get(name=role))
    return u


def make_client(name="ann", **kw):
    u = get_user_model().objects.create_user(name, password="p" * 12, first_name=name.title(), email=f"{name}@x.io", **kw)
    return Client.objects.create(user=u, country="AE", kyc_status="approved")


@override_settings(CRM_REQUIRE_2FA=False)
class CallAddressTests(TestCase):
    def test_the_address_is_fixed_for_a_user_but_not_guessable(self):
        a = calls.peer_id(7)
        self.assertEqual(a, calls.peer_id(7))                       # nothing to store: the same every time
        self.assertNotEqual(a, calls.peer_id(8))
        self.assertTrue(a.startswith("crm-user-7-"))
        self.assertNotEqual(a, "crm-user-7")                        # a bare number would let anyone take that address
        self.assertGreaterEqual(len(a.split("-")[-1]), 20)

    def test_caller_name_default_and_change(self):
        self.assertEqual(calls.caller_name(), "STG Markets")
        Setting.set("call_caller_name", "  Acme Capital ")
        self.assertEqual(calls.caller_name(), "Acme Capital")
        Setting.set("call_caller_name", "")
        self.assertEqual(calls.caller_name(), "STG Markets")


@override_settings(CRM_REQUIRE_2FA=False)
class CallStartTests(TestCase):
    def setUp(self):
        self.sales = make_staff("sally", "Sales")
        self.ann = make_client("ann")

    def start(self, cid):
        return self.client.post(reverse("call_start"), {"client_id": cid})

    def test_an_agent_gets_the_clients_address_and_the_caller_name_and_the_call_is_logged(self):
        Setting.set("call_caller_name", "Acme Capital")
        self.client.force_login(self.sales)
        r = self.start(self.ann.pk)
        d = r.json()
        self.assertEqual((r.status_code, d["ok"]), (200, True))
        self.assertEqual(d["peerId"], calls.peer_id(self.ann.user_id))
        self.assertEqual(d["callerName"], "Acme Capital")
        row = AuditLog.objects.get(action="voice_call_started")
        self.assertEqual((row.actor, row.client), (self.sales, self.ann))
        self.assertNotIn(d["peerId"], row.detail)                   # the secret address is never written down

    def test_only_staff_may_ask_and_only_by_post(self):
        self.assertEqual(self.start(self.ann.pk).status_code, 302)                          # signed out
        self.client.force_login(self.ann.user)
        self.assertIn(self.start(self.ann.pk).status_code, (302, 403))                      # a client
        self.client.force_login(self.sales)
        self.assertEqual(self.client.get(reverse("call_start")).status_code, 405)
        self.assertFalse(AuditLog.objects.filter(action="voice_call_started").exists())

    def test_unknown_staff_blocked_and_switched_off_are_refused(self):
        self.client.force_login(self.sales)
        self.assertEqual(self.start(99999).status_code, 404)
        self.assertEqual(self.start("x").status_code, 404)
        boss = make_client("bob"); boss.user.is_staff = True; boss.user.save()
        self.assertEqual(self.start(boss.pk).status_code, 400)                             # a staff login is not a client
        self.ann.user.is_active = False; self.ann.user.save()
        self.assertEqual(self.start(self.ann.pk).status_code, 400)
        self.ann.user.is_active = True; self.ann.user.save()
        Setting.set("calls_enabled", "0")
        self.assertEqual(self.start(self.ann.pk).status_code, 400)
        self.assertFalse(AuditLog.objects.filter(action="voice_call_started").exists())

    def test_an_area_limit_hides_calling(self):
        StaffAccess.objects.create(user=self.sales, limits={"clients": "none"})
        self.client.force_login(self.sales)
        self.assertEqual(self.start(self.ann.pk).status_code, 403)                         # a .json address: refused, not redirected
        StaffAccess.objects.filter(user=self.sales).update(limits={"clients": "view"})
        self.assertEqual(self.start(self.ann.pk).status_code, 403)                         # look only: no actions
        self.assertFalse(AuditLog.objects.filter(action="voice_call_started").exists())

    def test_the_window_reports_how_the_call_ended(self):
        self.client.force_login(self.sales)
        r = self.client.post(reverse("call_log"), {"client_id": self.ann.pk, "outcome": "connected", "seconds": "75"})
        self.assertEqual(r.status_code, 200)
        row = AuditLog.objects.get(action="voice_call_connected")
        self.assertEqual((row.client, row.detail), (self.ann, "75 s"))
        self.client.post(reverse("call_log"), {"client_id": self.ann.pk, "outcome": "no_answer"})
        self.assertTrue(AuditLog.objects.filter(action="voice_call_no_answer").exists())
        for bad in ({"client_id": self.ann.pk, "outcome": "made_up"}, {"client_id": "x", "outcome": "connected"}, {"client_id": 99999, "outcome": "connected"}):
            self.assertEqual(self.client.post(reverse("call_log"), bad).status_code, 400)


@override_settings(CRM_REQUIRE_2FA=False)
class CallPagesTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True))
        self.sales = make_staff("sally", "Sales")
        self.ann = make_client("ann")
        self.bob = make_client("bob")

    def test_the_call_window_opens_for_staff(self):
        self.client.force_login(self.sales)
        page = self.client.get(reverse("call_panel", args=[self.ann.pk]))
        self.assertContains(page, "Ann")
        self.assertContains(page, "STG Markets")
        self.assertContains(page, f'data-client-id="{self.ann.pk}"')
        self.assertContains(page, PEERJS)
        self.assertContains(page, "sha384-")                                              # the library is checked before it runs
        self.assertNotContains(page, calls.peer_id(self.ann.user_id))                     # the address only comes with the start call
        self.assertEqual(self.client.get(reverse("call_panel", args=[99999])).status_code, 404)

    def test_the_call_window_explains_when_it_cannot_call(self):
        self.client.force_login(self.sales)
        self.ann.user.is_active = False; self.ann.user.save()
        self.assertContains(self.client.get(reverse("call_panel", args=[self.ann.pk])), "login is blocked")
        Setting.set("calls_enabled", "0")
        self.assertContains(self.client.get(reverse("call_panel", args=[self.bob.pk])), "switched off")

    def test_clients_cannot_open_the_call_window(self):
        self.client.force_login(self.ann.user)
        self.assertIn(self.client.get(reverse("call_panel", args=[self.bob.pk])).status_code, (302, 403))

    def test_staff_pages_have_the_call_buttons(self):
        self.client.force_login(self.sales)
        self.assertContains(self.client.get(reverse("staff_clients")), reverse("call_panel", args=[self.ann.pk]))
        self.assertContains(self.client.get(reverse("staff_client_detail", args=[self.ann.pk])), "Call in app")
        Setting.set("calls_enabled", "0")
        self.assertNotContains(self.client.get(reverse("staff_clients")), reverse("call_panel", args=[self.ann.pk]))

    def test_a_clients_pages_carry_only_their_own_call_address(self):
        self.client.force_login(self.ann.user)
        page = self.client.get(reverse("client_home"))
        self.assertContains(page, f'data-peer-id="{calls.peer_id(self.ann.user_id)}"')
        self.assertNotContains(page, calls.peer_id(self.bob.user_id))
        self.assertContains(page, "js/call_client.js")
        self.assertContains(page, PEERJS)
        Setting.set("calls_enabled", "0")
        self.assertNotContains(self.client.get(reverse("client_home")), "call_client.js")

    def test_staff_pages_do_not_ring(self):
        self.client.force_login(self.sales)
        self.assertNotContains(self.client.get(reverse("staff_clients")), "call_client.js")

    def test_the_microphone_is_allowed_for_our_own_pages_only(self):
        self.client.force_login(self.ann.user)
        policy = self.client.get(reverse("client_home"))["Permissions-Policy"]
        self.assertIn("microphone=(self)", policy)
        self.assertIn("camera=(self)", policy)
        self.assertIn("geolocation=()", policy)


@override_settings(CRM_REQUIRE_2FA=False)
class CallSettingsTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True))

    def test_the_owner_changes_the_caller_name_and_the_switch(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("settings_general"))
        self.assertContains(page, "Voice calls")
        self.assertContains(page, reverse("call_settings"))
        self.client.post(reverse("call_settings"), {"call_caller_name": "Acme Capital", "calls_enabled": "1"})
        self.assertEqual((calls.caller_name(), calls.calls_enabled()), ("Acme Capital", True))
        self.client.post(reverse("call_settings"), {"call_caller_name": "Acme Capital"})      # box not ticked
        self.assertFalse(calls.calls_enabled())
        self.assertTrue(AuditLog.objects.filter(action="settings_changed", detail__contains="call_caller_name").exists())

    def test_a_too_long_name_is_refused_and_others_cannot_change_it(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("call_settings"), {"call_caller_name": "x" * 61, "calls_enabled": "1"})
        self.assertEqual(calls.caller_name(), "STG Markets")
        sales = make_staff("sally", "Sales")
        self.client.force_login(sales)
        self.client.post(reverse("call_settings"), {"call_caller_name": "Hijack", "calls_enabled": "1"})
        self.assertEqual(calls.caller_name(), "STG Markets")
