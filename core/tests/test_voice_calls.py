"""Voice calls inside the CRM: who may call, the client's call address, the caller name, the audit log and the pages that carry the scripts."""

import json
import os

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
class RelayServerTests(TestCase):
    """The relay (TURN) server is what lets a phone on mobile data and a laptop hear each other."""

    def env(self, **kw):
        from unittest import mock
        base = {"CRM_TURN_URLS": "", "CRM_TURN_SECRET": "", "CRM_TURN_USERNAME": "", "CRM_TURN_CREDENTIAL": ""}
        return mock.patch.dict("os.environ", {**base, **kw})

    def test_nothing_is_sent_when_no_relay_is_set_up(self):
        with self.env():
            self.assertEqual(calls.ice_servers(5), [])
            self.assertEqual(calls.ice_json(5), "")

    def test_a_shared_secret_gives_each_user_a_login_that_expires(self):
        import base64, hashlib, hmac, time
        with self.env(CRM_TURN_URLS="turn:t.example.com:3478?transport=udp, turn:t.example.com:3478?transport=tcp", CRM_TURN_SECRET="s3cret"):
            (srv,) = calls.ice_servers(5)
        self.assertEqual(len(srv["urls"]), 2)
        stamp, uid = srv["username"].split(":")
        self.assertEqual(uid, "5")
        self.assertGreater(int(stamp), time.time() + 80000)                    # about a day
        want = base64.b64encode(hmac.new(b"s3cret", srv["username"].encode(), hashlib.sha1).digest()).decode()
        self.assertEqual(srv["credential"], want)                              # what coturn checks

    def test_a_fixed_login_works_and_half_a_login_is_ignored(self):
        with self.env(CRM_TURN_URLS="turn:t.example.com:3478", CRM_TURN_USERNAME="u", CRM_TURN_CREDENTIAL="p"):
            self.assertEqual(calls.ice_servers(5), [{"urls": ["turn:t.example.com:3478"], "username": "u", "credential": "p"}])
        with self.env(CRM_TURN_URLS="turn:t.example.com:3478", CRM_TURN_USERNAME="u"):
            self.assertEqual(calls.ice_servers(5), [])

    def test_pages_get_the_relay_but_never_the_secret(self):
        ann = make_client("ann")
        sales = make_staff("sally", "Sales")
        with self.env(CRM_TURN_URLS="turn:t.example.com:3478", CRM_TURN_SECRET="s3cret-value"):
            self.client.force_login(ann.user)
            page = self.client.get(reverse("client_home"))
            self.assertContains(page, "turn:t.example.com:3478")
            self.assertNotContains(page, "s3cret-value")
            self.client.force_login(sales)
            panel = self.client.get(reverse("call_panel", args=[ann.pk]))
            self.assertContains(panel, "turn:t.example.com:3478")
            self.assertNotContains(panel, "s3cret-value")
        with self.env():
            self.client.force_login(ann.user)
            self.assertContains(self.client.get(reverse("client_home")), 'data-ice=""')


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
        self.client.post(reverse("call_log"), {"client_id": self.ann.pk, "outcome": "screen_shared", "seconds": "40"})
        shared = AuditLog.objects.get(action="voice_call_screen_shared")
        self.assertEqual((shared.client, shared.detail), (self.ann, "40 s"))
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

    def test_the_address_the_agent_calls_is_the_one_the_clients_page_registers(self):
        """If these two ever differ, every call says "offline" even though the client has the CRM open."""
        self.client.force_login(self.ann.user)
        page = self.client.get(reverse("client_home")).content.decode()
        registered = page.split('data-peer-id="')[1].split('"')[0]
        self.client.force_login(self.sales)
        called = self.client.post(reverse("call_start"), {"client_id": self.ann.pk}).json()["peerId"]
        self.assertEqual(registered, called)

    def test_every_client_page_can_receive_a_call(self):
        """A client sitting on any page of the app must be reachable, not only on the dashboard."""
        self.client.force_login(self.ann.user)
        for name in ("client_home", "client_wallet", "client_profile", "client_money", "client_summary", "client_documents",
                     "client_events", "client_terminal", "client_kyc", "client_tickets"):
            page = self.client.get(reverse(name))
            if page.status_code != 200:                                  # a page that sends the client elsewhere is not a page they sit on
                continue
            self.assertContains(page, 'id="crm-call-root"', msg_prefix=name)
            self.assertContains(page, "js/call_client.js", msg_prefix=name)

    def test_the_status_pill_and_its_reasons_are_in_the_script(self):
        """The client sees "Ready to receive calls" or the reason it is not ready."""
        from django.contrib.staticfiles import finders
        js = open(finders.find("js/call_client.js"), encoding="utf-8").read()
        for text in ("Ready to receive calls", "Cannot receive calls: ", "Calls: connecting..."):
            self.assertIn(text, js)
        service = open(finders.find("js/callService.js"), encoding="utf-8").read()
        self.assertIn("another tab or device", service)                 # same login open twice: the second one is told why
        self.assertIn("[calls] ", service)                              # errors go to the console

    def test_connected_is_shown_only_when_the_audio_path_is_open(self):
        """A call that says Connected but carries no voice (and cannot be ended) was this: "stream" arrives before the networks connect."""
        from django.contrib.staticfiles import finders
        read = lambda p: open(finders.find(p), encoding="utf-8").read()
        service, agent, client = read("js/callService.js"), read("js/call_agent.js"), read("js/call_client.js")
        self.assertIn("function watchIce", service)
        self.assertIn("iceconnectionstatechange", service)
        self.assertIn("Could not connect the audio", service)
        self.assertIn("C.watchIce(", agent)
        self.assertIn("C.watchIce(", client)
        self.assertNotIn('c.state = "connected"; c.t0 = Date.now();\n      var a = $("cc-audio")', agent)      # no longer set on "stream"
        self.assertIn("Tap to hear", client)

    def test_the_caller_hears_ringing_and_the_client_is_told_to_tap_for_the_ringtone(self):
        from django.contrib.staticfiles import finders
        read = lambda p: open(finders.find(p), encoding="utf-8").read()
        self.assertIn("Ringback", read("js/callService.js"))
        agent = read("js/call_agent.js")
        self.assertIn("ringback.unlock()", agent)                        # inside the click, or the browser keeps it silent
        self.assertIn("ringback.start()", agent)
        self.assertIn("ringback.stop()", agent)
        self.assertIn("turn the ringtone on", read("js/call_client.js"))

    def test_screen_sharing_is_asked_by_the_agent_and_decided_by_the_client(self):
        from django.contrib.staticfiles import finders
        read = lambda p: open(finders.find(p), encoding="utf-8").read()
        agent, client = read("js/call_agent.js"), read("js/call_client.js")
        self.assertIn('t: "screen-ask"', agent)
        self.assertIn("askedScreen", agent)                              # a screen is accepted only after we asked
        self.assertIn("call.peer !== c.target", agent)                   # and only from the client we are talking to
        self.assertIn("getDisplayMedia", client)                         # the browser's own picker, after the person's tap
        self.assertIn('why: "unsupported"', client)                      # phones: say so instead of failing quietly
        self.assertIn("Not now", client)
        self.client.force_login(self.sales)
        panel = self.client.get(reverse("call_panel", args=[self.ann.pk]))
        self.assertContains(panel, 'id="cc-screen"')
        self.assertContains(panel, 'id="cc-video"')

    def test_mute_and_hold_like_a_phone_on_both_sides(self):
        from django.contrib.staticfiles import finders
        read = lambda p: open(finders.find(p), encoding="utf-8").read()
        service, agent, client = read("js/callService.js"), read("js/call_agent.js"), read("js/call_client.js")
        self.assertIn("function MicState", service)
        self.assertIn("t.enabled = on", service)                         # mute and hold switch the microphone off, nothing else
        self.assertIn("holdTheirs", service)                             # the held side goes quiet too
        self.assertIn("this.o.audio.muted = this.holdMine", service)     # and the one holding stops hearing
        for js in (agent, client):
            self.assertIn("new C.MicState", js)
            self.assertIn("mic.onMessage(d)", js)
            self.assertIn("mic.reset()", js)                             # a new call never starts muted or on hold
        self.assertIn('"Resume"', client)
        self.client.force_login(self.sales)
        panel = self.client.get(reverse("call_panel", args=[self.ann.pk]))
        for ident in ("cc-mute", "cc-hold", "cc-line"):
            self.assertContains(panel, f'id="{ident}"')

    def test_iphone_sound_is_unlocked_inside_the_tap(self):
        from django.contrib.staticfiles import finders
        read = lambda p: open(finders.find(p), encoding="utf-8").read()
        service, client, agent = read("js/callService.js"), read("js/call_client.js"), read("js/call_agent.js")
        self.assertIn("function unlockElement", service)
        self.assertIn("audioSession", service)                                   # the silent switch must not mute a call
        # answer() waits for the microphone, so the voice element is unlocked before that wait
        body = client[client.index("async function answer()"):]
        self.assertLess(body.index("C.unlockElement(audio)"), body.index("await navigator.mediaDevices.getUserMedia"))
        self.assertIn("C.unlockElement($(\"cc-audio\"))", agent)
        for ev in ('"click"', '"touchend"'):                                      # iPhone does not accept pointerdown / touchstart
            self.assertIn(ev, client)
        self.assertIn("Tap the screen once to hear the ringtone", client)

    def test_push_test_command_shows_the_answer_of_each_device(self):
        import io
        from unittest import mock
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from pywebpush import WebPushException
        from core.models import PushSubscription
        _, _, k = _device_keys()
        PushSubscription.objects.create(user=self.ann.user, endpoint="https://web.push.apple.com/abc", **k)
        PushSubscription.objects.create(user=self.ann.user, endpoint="https://fcm.googleapis.com/fcm/send/xyz", **k)
        bad = mock.Mock(status_code=403, text="BadJwtToken")
        def fake(**kw):
            if "apple" in kw["subscription_info"]["endpoint"]:
                raise WebPushException("no", response=bad)
        out = io.StringIO()
        with mock.patch.dict("os.environ", _vapid_env()), mock.patch("pywebpush.webpush", side_effect=fake):
            call_command("push_test", self.ann.pk, stdout=out)
        text = out.getvalue()
        self.assertIn("web.push.apple.com: REFUSED (status 403) BadJwtToken", text)
        self.assertIn("fcm.googleapis.com: accepted", text)
        self.assertEqual(PushSubscription.objects.count(), 2)                      # a test never deletes anything
        self.assertNotIn(k["auth"], text)
        with mock.patch.dict("os.environ", _vapid_env()), self.assertRaises(CommandError):
            call_command("push_test", 99999, stdout=io.StringIO())

    def test_the_call_window_repeats_the_notification_while_waiting(self):
        from django.contrib.staticfiles import finders
        agent = open(finders.find("js/call_agent.js"), encoding="utf-8").read()
        self.assertIn('again: "1"', agent)
        self.assertIn("c.pushes < 6", agent)                             # a few repeats, not a flood
        sw = open(finders.find("js/call_sw.js"), encoding="utf-8").read()
        self.assertIn("renotify: true", sw)
        self.assertIn("silent: false", sw)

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


# ---------------------------------------------------------------- notifications while the CRM is closed

def _vapid_env():
    """A throwaway key pair, as make_vapid_keys would write."""
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    return {"CRM_VAPID_PUBLIC_KEY": b64(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)),
            "CRM_VAPID_PRIVATE_KEY": b64(key.private_numbers().private_value.to_bytes(32, "big"))}


def _device_keys():
    """What a browser would hand over when the person turns notifications on."""
    import base64, os
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    return key, auth, {"p256dh": b64(pub), "auth": b64(auth)}


@override_settings(CRM_REQUIRE_2FA=False)
class PushTests(TestCase):
    def setUp(self):
        from unittest import mock
        self.ann = make_client("ann")
        self.bob = make_client("bob")
        self.sales = make_staff("sally", "Sales")
        self.env = mock.patch.dict("os.environ", _vapid_env())
        self.env.start()
        self.addCleanup(self.env.stop)

    def subscribe(self, endpoint="https://push.example.com/abc", keys=None):
        _, _, k = _device_keys()
        body = {"endpoint": endpoint, "keys": keys or k}
        return self.client.post(reverse("call_push_subscribe"), json.dumps(body), content_type="application/json")

    def test_the_key_is_given_only_to_a_client_and_only_when_set_up(self):
        self.client.force_login(self.ann.user)
        d = self.client.get(reverse("call_push_key")).json()
        self.assertTrue(d["enabled"])
        self.assertEqual(d["publicKey"], os.environ["CRM_VAPID_PUBLIC_KEY"])              # the public half only; the private one never leaves the server
        self.assertNotIn(os.environ["CRM_VAPID_PRIVATE_KEY"], json.dumps(d))
        self.client.force_login(self.sales)
        self.assertEqual(self.client.get(reverse("call_push_key")).json(), {"enabled": False, "publicKey": ""})
        from unittest import mock
        with mock.patch.dict("os.environ", {"CRM_VAPID_PRIVATE_KEY": ""}):
            self.client.force_login(self.ann.user)
            self.assertFalse(self.client.get(reverse("call_push_key")).json()["enabled"])
        self.client.logout()
        self.assertEqual(self.client.get(reverse("call_push_key")).status_code, 302)

    def test_a_client_turns_notifications_on_and_off_for_this_device(self):
        from core.models import PushSubscription
        self.client.force_login(self.ann.user)
        self.assertEqual(self.subscribe().status_code, 200)
        self.assertEqual(PushSubscription.objects.get().user, self.ann.user)
        self.subscribe()                                                            # the same device again: no duplicate
        self.assertEqual(PushSubscription.objects.count(), 1)
        self.client.force_login(self.bob.user)                                      # a shared device, another login: it moves to them
        self.subscribe()
        self.assertEqual(PushSubscription.objects.get().user, self.bob.user)
        self.client.force_login(self.ann.user)                                      # one person cannot remove another's
        self.client.post(reverse("call_push_unsubscribe"), json.dumps({"endpoint": "https://push.example.com/abc"}), content_type="application/json")
        self.assertEqual(PushSubscription.objects.count(), 1)
        self.client.force_login(self.bob.user)
        self.client.post(reverse("call_push_unsubscribe"), json.dumps({"endpoint": "https://push.example.com/abc"}), content_type="application/json")
        self.assertEqual(PushSubscription.objects.count(), 0)

    def test_bad_subscriptions_are_refused(self):
        from core.models import PushSubscription
        self.client.force_login(self.ann.user)
        _, _, good = _device_keys()
        for body in ({"endpoint": "http://push.example.com/x", "keys": good},                 # not https
                     {"endpoint": "https://push.example.com/" + "a" * 800, "keys": good},     # too long
                     {"endpoint": "https://push.example.com/x", "keys": {"p256dh": "x", "auth": "y"}},
                     {"endpoint": "https://push.example.com/x"}, {"keys": good}):
            r = self.client.post(reverse("call_push_subscribe"), json.dumps(body), content_type="application/json")
            self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post(reverse("call_push_subscribe"), "not json", content_type="application/json").status_code, 400)
        self.client.force_login(self.sales)                                          # staff do not get calls
        self.assertEqual(self.subscribe().status_code, 400)
        self.assertEqual(PushSubscription.objects.count(), 0)

    def test_the_agent_can_notify_only_an_active_client_and_it_is_logged(self):
        from unittest import mock
        self.client.force_login(self.sales)
        with mock.patch("core.push.send_call_push", return_value=2) as send:
            r = self.client.post(reverse("call_notify"), {"client_id": self.ann.pk})
        self.assertEqual(r.json(), {"ok": True, "sent": 2, "enabled": True})
        send.assert_called_once_with(self.ann.user, "STG Markets")
        self.assertEqual(AuditLog.objects.get(action="voice_call_push").detail, "2 device(s)")
        with mock.patch("core.push.send_call_push", return_value=1):                          # the window's repeats are not logged again
            self.client.post(reverse("call_notify"), {"client_id": self.ann.pk, "again": "1"})
        self.assertEqual(AuditLog.objects.filter(action="voice_call_push").count(), 1)
        self.assertEqual(self.client.get(reverse("call_notify")).status_code, 405)
        self.assertEqual(self.client.post(reverse("call_notify"), {"client_id": 9999}).status_code, 404)
        self.ann.user.is_active = False; self.ann.user.save()
        self.assertEqual(self.client.post(reverse("call_notify"), {"client_id": self.ann.pk}).status_code, 400)
        self.client.force_login(self.bob.user)
        self.assertIn(self.client.post(reverse("call_notify"), {"client_id": self.ann.pk}).status_code, (302, 403))
        StaffAccess.objects.create(user=self.sales, limits={"clients": "view"})
        self.client.force_login(self.sales)
        self.assertEqual(self.client.post(reverse("call_notify"), {"client_id": self.bob.pk}).status_code, 403)

    def test_the_message_really_arrives_locked_to_the_device_and_signed(self):
        """A local server stands in for the push service; the device's own key opens what it receives."""
        import http.server, threading, http_ece
        from core import push
        from core.models import PushSubscription
        got = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got["headers"] = dict(self.headers)
                got["body"] = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(201); self.end_headers()
            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        key, auth, keys = _device_keys()
        PushSubscription.objects.create(user=self.ann.user, endpoint=f"http://127.0.0.1:{server.server_port}/push", **keys)
        self.assertEqual(push.send_call_push(self.ann.user, "Acme Capital"), 1)
        text = http_ece.decrypt(got["body"], private_key=key, auth_secret=auth, version="aes128gcm")
        self.assertEqual(json.loads(text)["title"], "Acme Capital is calling")
        h = {k.lower(): v for k, v in got["headers"].items()}
        self.assertTrue(h["authorization"].startswith("vapid "))                      # proves who sent it
        self.assertEqual(h["content-encoding"], "aes128gcm")
        self.assertEqual((h["ttl"], h["urgency"]), ("60", "high"))
        self.assertIsNotNone(PushSubscription.objects.get().last_sent)
        got.clear()
        self.assertEqual(push.send_call_push(self.ann.user, "Acme Capital"), 1)       # a second call within seconds is not sent again
        self.assertEqual(got, {})

    def test_a_removed_device_is_forgotten_and_trouble_never_breaks_the_call(self):
        from unittest import mock
        from pywebpush import WebPushException
        from core import push
        from core.models import PushSubscription
        _, _, k = _device_keys()
        PushSubscription.objects.create(user=self.ann.user, endpoint="https://push.example.com/gone", **k)
        PushSubscription.objects.create(user=self.ann.user, endpoint="https://push.example.com/slow", **k)
        gone = mock.Mock(status_code=410)
        def fake(**kw):
            if kw["subscription_info"]["endpoint"].endswith("gone"):
                raise WebPushException("gone", response=gone)
            raise OSError("network down")
        with mock.patch("pywebpush.webpush", side_effect=fake):
            self.assertEqual(push.send_call_push(self.ann.user, "STG Markets"), 0)
        self.assertEqual(list(PushSubscription.objects.values_list("endpoint", flat=True)), ["https://push.example.com/slow"])

    def test_nothing_is_sent_when_the_keys_are_missing(self):
        from unittest import mock
        from core import push
        from core.models import PushSubscription
        _, _, k = _device_keys()
        PushSubscription.objects.create(user=self.ann.user, endpoint="https://push.example.com/x", **k)
        with mock.patch.dict("os.environ", {"CRM_VAPID_PRIVATE_KEY": ""}), mock.patch("pywebpush.webpush") as w:
            self.assertEqual(push.send_call_push(self.ann.user, "STG Markets"), 0)
        w.assert_not_called()

    def test_the_key_command_writes_once_and_never_prints_the_private_key(self):
        import io, tempfile
        from pathlib import Path
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("CRM_SECRET_KEY=abc\nCRM_VAPID_PUBLIC_KEY=\n", encoding="utf-8")
            out = io.StringIO()
            with override_settings(BASE_DIR=tmp):
                call_command("make_vapid_keys", stdout=out)
                text = (Path(tmp) / ".env").read_text(encoding="utf-8")
                private = [l for l in text.splitlines() if l.startswith("CRM_VAPID_PRIVATE_KEY=")][0].split("=", 1)[1]
                self.assertIn("CRM_SECRET_KEY=abc", text)                              # the rest of .env is kept
                self.assertGreater(len(private), 40)
                self.assertNotIn(private, out.getvalue())
                self.assertEqual(text.count("CRM_VAPID_PUBLIC_KEY="), 1)
                with self.assertRaises(CommandError):                                  # never replaces working keys
                    call_command("make_vapid_keys", stdout=io.StringIO())

    def test_service_worker_manifest_and_page_links(self):
        sw = self.client.get(reverse("call_sw"))
        self.assertEqual(sw.status_code, 200)
        self.assertEqual(sw["Service-Worker-Allowed"], "/")
        self.assertIn("javascript", sw["Content-Type"])
        self.assertContains(sw, "showNotification")
        self.assertNotContains(sw, "caches.")                                            # caches nothing
        self.assertNotContains(sw, '"fetch"')                                            # and answers no requests
        m = self.client.get(reverse("call_manifest"))
        self.assertEqual(json.loads(m.content)["display"], "standalone")
        self.client.force_login(self.ann.user)
        page = self.client.get(reverse("client_home"))
        self.assertContains(page, reverse("call_manifest"))
        self.assertContains(page, f'data-sw="{reverse("call_sw")}"')
        self.client.force_login(self.sales)
        self.assertNotContains(self.client.get(reverse("staff_clients")), "call.webmanifest")

    def test_the_agent_window_notifies_then_waits_and_the_client_has_a_button(self):
        from django.contrib.staticfiles import finders
        read = lambda p: open(finders.find(p), encoding="utf-8").read()
        agent, client = read("js/call_agent.js"), read("js/call_client.js")
        self.assertIn("NOTIFY_URL", agent)
        self.assertIn("They have not turned on call notifications", agent)
        self.assertIn("Waiting for the client to open the CRM", agent)
        self.assertIn("c.waitUntil", agent)
        self.assertIn("Turn on call notifications", client)
        self.assertIn("requestPermission", client)
        self.assertIn("Home Screen", client)                                              # the iPhone note
        self.client.force_login(self.sales)
        self.assertContains(self.client.get(reverse("call_panel", args=[self.ann.pk])), reverse("call_notify"))
