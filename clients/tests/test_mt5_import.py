"""Bring existing MT5 users into the CRM by email, then invite them to choose a password. MT5 is only read."""

import copy
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from clients import mt5_import as imp
from clients.models import AuditLog, Client, TradingAccount
from clients.tests import make_owner
from mt5.importer import import_groups
from mt5.manager_service import _FAKE_ACCOUNTS
from mt5.models import GroupMapping, MT5Group
from mt5.tests.test_importer import SAMPLE

U = get_user_model()
LOCMEM = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}
CONSOLE = {"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}


def acct(group, email, name="Some Trader", balance=100.0):
    return {"name": name, "email": email, "group": group, "leverage": 100, "balance": balance, "credit": 0.0, "deals": []}


@override_settings(CRM_MT5_FAKE="1", MAILERS=LOCMEM)
class Mt5ImportTests(TestCase):
    def setUp(self):
        saved = copy.deepcopy(_FAKE_ACCOUNTS)
        _FAKE_ACCOUNTS.clear()
        self.addCleanup(lambda: (_FAKE_ACCOUNTS.clear(), _FAKE_ACCOUNTS.update(saved)))
        import_groups(SAMPLE, "json")
        names = [g["name"] for g in SAMPLE["groups"]]
        self.live, self.demo = names[0], names[1]
        GroupMapping.objects.filter(group__name=self.live).update(kind="live", open_for_new_accounts=True)
        GroupMapping.objects.filter(group__name=self.demo).update(kind="demo")
        self.owner = make_owner(U.objects.create_user("owner", password="s" * 12, is_staff=True, email="boss@x.io"))
        bob = U.objects.create_user("bob@x.io", email="bob@x.io", password="p" * 12, first_name="Bob")
        self.bob = Client.objects.create(user=bob, country="AE")
        _FAKE_ACCOUNTS.update({
            800001: acct(self.live, "ann@x.io", "Ann Lee"), 800002: acct(self.live, "ANN@x.io", "Ann Lee"),
            800003: acct(self.live, "bob@x.io", "Bob B"), 800004: acct(self.live, ""), 800005: acct(self.live, "not-an-email"),
            800006: acct(self.demo, "demo@x.io"), 800007: acct(self.live, "boss@x.io"), 800008: acct("real" + chr(92) + "nowhere", "z@x.io"),
            800009: acct(self.live, "linked@x.io")})
        group = MT5Group.objects.get(name=self.live)
        other = Client.objects.create(user=U.objects.create_user("linked@x.io", email="linked@x.io", password="p" * 12), country="AE")
        TradingAccount.objects.create(client=other, login=800009, group=group, kind="live", leverage=100)

    def test_the_plan_matches_by_email_and_says_why_others_are_left_out(self):
        plan = imp.build_plan()
        self.assertEqual((plan.total, plan.to_create, plan.to_attach, plan.accounts), (9, 1, 1, 3))
        ann = next(r for r in plan.rows if r.email == "ann@x.io")
        self.assertEqual(sorted(u.login for u in ann.logins), [800001, 800002])        # two logins, one person, any letter case
        self.assertEqual(next(r for r in plan.rows if r.email == "bob@x.io").client, self.bob)
        self.assertEqual(dict(plan.skipped), {"no_email": 1, "bad_email": 1, "not_real": 1, "staff": 1, "unmapped": 1, "linked": 1})
        self.assertEqual(Client.objects.count(), 2)                                  # a plan writes nothing

    def test_logins_named_in_the_exclude_list_are_left_out_with_a_reason(self):
        plan = imp.build_plan(exclude={800001})
        self.assertEqual(plan.skipped["excluded"], 1)
        ann = next(r for r in plan.rows if r.email == "ann@x.io")
        self.assertEqual([u.login for u in ann.logins], [800002])
        self.assertIn((800001, self.live, imp.SKIP_REASONS["excluded"]), plan.skipped_accounts)

    def test_apply_creates_clients_links_accounts_and_can_run_twice(self):
        done = imp.apply_plan(self.owner)
        self.assertEqual((done["created"], done["matched"], done["attached"], done["errors"]), (1, 1, 3, []))
        ann = Client.objects.get(user__email="ann@x.io")
        self.assertTrue(ann.imported_from_mt5)
        self.assertFalse(ann.user.has_usable_password())                             # cannot log in until the person chooses one
        self.assertEqual((ann.user.first_name, ann.user.last_name, ann.kyc_status), ("Ann", "Lee", "not_started"))
        self.assertEqual(sorted(ann.accounts.values_list("login", flat=True)), [800001, 800002])
        self.assertEqual(self.bob.accounts.get().login, 800003)
        self.bob.refresh_from_db()
        self.assertFalse(self.bob.imported_from_mt5)                                 # an existing client is not re-invited
        self.assertTrue(self.bob.user.has_usable_password())
        self.assertEqual(Client.objects.filter(imported_from_mt5=True).count(), 1)
        self.assertTrue(AuditLog.objects.filter(action="client_imported", client=ann).exists())
        again = imp.apply_plan(self.owner)
        self.assertEqual((again["created"], again["matched"], again["attached"]), (0, 0, 0))
        self.assertEqual(TradingAccount.objects.count(), 4)
        self.assertEqual(len(mail.outbox), 0)                                        # importing never sends mail
        self.assertEqual(_FAKE_ACCOUNTS[800001]["balance"], 100.0)                  # and never changes MT5

    def test_only_the_owner_can_open_the_page_and_nothing_happens_without_the_tick(self):
        self.client.force_login(U.objects.create_user("fin", password="s" * 12, is_staff=True))
        self.assertNotEqual(self.client.get(reverse("staff_mt5_import")).status_code, 200)
        self.client.force_login(self.owner)
        page = self.client.get(reverse("staff_mt5_import"))
        self.assertContains(page, "New clients to create")
        self.assertContains(page, "No email on the MT5 account")
        self.assertContains(self.client.post(reverse("staff_mt5_import"), {"action": "import"}, follow=True), "Tick the box")
        self.assertEqual(Client.objects.count(), 2)
        r = self.client.post(reverse("staff_mt5_import"), {"action": "import", "confirm": "on"}, follow=True)
        self.assertContains(r, "Imported: 1 new client(s)")
        self.assertEqual(Client.objects.count(), 3)
        csv = self.client.get(reverse("staff_mt5_import") + "?csv=1")
        self.assertEqual(csv["Content-Type"], "text/csv")

    def test_invitations_go_out_in_batches_and_the_link_lets_the_person_choose_a_password(self):
        for n in range(3):
            _FAKE_ACCOUNTS[810000 + n] = acct(self.live, f"new{n}@x.io", f"New {n}")
        imp.apply_plan(self.owner)
        self.assertEqual(len(imp.waiting_invitations()), 4)
        first = imp.send_invitations(self.owner, "https://crm.example.com", limit=3)
        self.assertEqual((first["sent"], first["left"], len(mail.outbox)), (3, 1, 3))
        self.assertEqual(imp.send_invitations(self.owner, "https://crm.example.com")["sent"], 1)
        self.assertEqual(imp.send_invitations(self.owner, "https://crm.example.com")["sent"], 0)      # nobody is invited twice
        msg = next(m for m in mail.outbox if m.to == ["ann@x.io"])
        link = next(line for line in msg.body.splitlines() if line.startswith("https://crm.example.com/reset/"))
        path = link.replace("https://crm.example.com", "")
        page = self.client.get(path, follow=True)
        self.assertEqual(page.status_code, 200)
        ok = self.client.post(page.request["PATH_INFO"], {"new_password1": "A-Strong-pass-77", "new_password2": "A-Strong-pass-77"})
        self.assertEqual(ok.status_code, 302)
        self.assertTrue(Client.objects.get(user__email="ann@x.io").user.check_password("A-Strong-pass-77"))
        self.assertTrue(self.client.login(username="ann@x.io", password="A-Strong-pass-77"))

    @override_settings(MAILERS=CONSOLE)
    def test_nothing_is_marked_as_invited_while_email_is_not_set_up(self):
        imp.apply_plan(self.owner)
        from clients.services import AccountRuleError
        with self.assertRaises(AccountRuleError):
            imp.send_invitations(self.owner, "https://crm.example.com")
        self.assertEqual(Client.objects.filter(invited_at__isnull=False).count(), 0)

    def test_a_failed_send_is_not_marked_and_the_others_still_go(self):
        imp.apply_plan(self.owner)
        _FAKE_ACCOUNTS[820000] = acct(self.live, "second@x.io")
        imp.apply_plan(self.owner)
        calls = {"n": 0}
        real = imp.EmailMultiAlternatives.send

        def flaky(self_, *a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("mail server said no")
            return real(self_, *a, **k)
        with mock.patch.object(imp.EmailMultiAlternatives, "send", flaky):
            r = imp.send_invitations(self.owner, "https://crm.example.com")
        self.assertEqual((r["sent"], r["failed"]), (1, 1))
        self.assertEqual(Client.objects.filter(imported_from_mt5=True, invited_at__isnull=True).count(), 1)     # the failed one can be tried again

    def test_invitation_links_last_two_weeks_but_a_tampered_one_fails(self):
        imp.apply_plan(self.owner)
        user = Client.objects.get(user__email="ann@x.io").user
        token = imp.invite_token_generator.make_token(user)
        gate = imp.AnyResetToken()
        self.assertTrue(gate.check_token(user, token))
        self.assertFalse(gate.check_token(user, token[:-2] + "xx"))
        self.assertTrue(gate.check_token(user, imp.default_token_generator.make_token(user)))       # normal reset links still work
        with mock.patch.object(imp.InviteTokenGenerator, "_now", return_value=imp.invite_token_generator._now() + __import__("datetime").timedelta(days=13)):
            self.assertTrue(gate.check_token(user, token))
        with mock.patch.object(imp.InviteTokenGenerator, "_now", return_value=imp.invite_token_generator._now() + __import__("datetime").timedelta(days=15)):
            self.assertFalse(gate.check_token(user, token))


@override_settings(CRM_MT5_FAKE="1", MAILERS=LOCMEM)
class SavedReadTests(Mt5ImportTests):
    """The same import, from a saved read of the server: it must not connect to MT5 at all."""

    def test_a_saved_read_gives_the_same_plan_without_connecting_and_lists_each_skipped_account(self):
        import os
        import tempfile
        live_plan = imp.build_plan()
        path = os.path.join(tempfile.mkdtemp(), "read.json")
        imp.save_read(imp.read_server(), path)
        saved = imp.load_read(path)
        with mock.patch("clients.mt5_import.get_manager_service", side_effect=AssertionError("must not connect")):
            plan = imp.build_plan(saved)
            done = imp.apply_plan(self.owner, read=saved)
        self.assertEqual((plan.to_create, plan.to_attach, plan.accounts, dict(plan.skipped)), (live_plan.to_create, live_plan.to_attach, live_plan.accounts, dict(live_plan.skipped)))
        self.assertEqual((done["created"], done["matched"], done["attached"], done["errors"]), (1, 1, 3, []))
        self.assertEqual(sorted(a[0] for a in plan.skipped_accounts), [800004, 800005, 800006, 800007, 800008, 800009])
        self.assertTrue(all(len(a) == 3 and a[2] for a in plan.skipped_accounts))
        self.assertEqual(TradingAccount.objects.get(login=800001).backend, "fake")


class DatabaseChoiceTests(TestCase):
    def engine(self, **env):
        import os
        import subprocess
        import sys
        from django.conf import settings
        base = {**{k: v for k, v in os.environ.items() if not k.startswith("CRM_DB_")}, **{k: "" for k in ("CRM_DB_ENGINE", "CRM_DB_URL", "CRM_DB_PATH", "CRM_DB_NAME", "CRM_DB_USER", "CRM_DB_PASSWORD", "CRM_DB_HOST", "CRM_DB_PORT", "CRM_DB_SSLMODE")}}   # empty, so the real .env cannot leak into the test
        out = subprocess.run([sys.executable, "-c", "import crm.settings as s; d=s.DATABASES['default']; print(d['ENGINE'], d['NAME'])"],
                             cwd=settings.BASE_DIR, env={**base, "CRM_DEBUG": "1", **env}, capture_output=True, text=True, timeout=60)
        return out.stdout.strip()

    def test_the_database_is_chosen_in_the_environment(self):
        self.assertTrue(self.engine().startswith("django.db.backends.sqlite3"))
        self.assertTrue(self.engine(CRM_DB_PATH="other.db").endswith("other.db"))
        self.assertEqual(self.engine(CRM_DB_ENGINE="postgres", CRM_DB_NAME="stg"), "django.db.backends.postgresql stg")

    def test_one_link_is_split_into_the_database_settings_and_a_placeholder_is_ignored(self):
        import os
        import subprocess
        import sys
        from django.conf import settings
        base = {**{k: v for k, v in os.environ.items() if not k.startswith("CRM_DB_")}, **{k: "" for k in ("CRM_DB_ENGINE", "CRM_DB_URL", "CRM_DB_PATH", "CRM_DB_NAME", "CRM_DB_USER", "CRM_DB_PASSWORD", "CRM_DB_HOST", "CRM_DB_PORT", "CRM_DB_SSLMODE")}}   # empty, so the real .env cannot leak into the test

        def read(**env):
            code = "import crm.settings as s; d=s.DATABASES['default']; print(d['ENGINE'], d.get('USER'), d.get('PASSWORD'), d.get('HOST'), d.get('PORT'), d['NAME'], d.get('OPTIONS', {}).get('sslmode', ''))"
            return subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env={**base, "CRM_DEBUG": "1", **env}, capture_output=True, text=True, timeout=60).stdout.strip()
        link = "postgresql://postgres.abc:p%40ss%23w@aws.pooler.example.com:5432/postgres"
        self.assertEqual(read(CRM_DB_ENGINE="postgres", CRM_DB_URL=link, CRM_DB_SSLMODE="require"),
                         "django.db.backends.postgresql postgres.abc p@ss#w aws.pooler.example.com 5432 postgres require")
        self.assertTrue(read(CRM_DB_ENGINE="postgres", CRM_DB_URL="PASTE_SUPABASE_CONNECTION_STRING_HERE", CRM_DB_SSLMODE="require").startswith("django.db.backends.sqlite3"))
        self.assertTrue(read(CRM_DB_ENGINE="postgres", CRM_DB_URL="postgresql://u.x:[YOUR-DATABASE-PASSWORD]@h.pooler.supabase.com:5432/postgres").startswith("django.db.backends.sqlite3"))
        self.assertEqual(read(CRM_DB_ENGINE="postgres", CRM_DB_URL="mysql://x:y@h/db"), "")                  # a wrong kind of link is refused, not guessed
        # a database on another machine is reached encrypted unless told otherwise; one on this computer may skip it
        self.assertTrue(read(CRM_DB_ENGINE="postgres", CRM_DB_NAME="stg", CRM_DB_HOST="db.example.com").endswith("require"))
        self.assertTrue(read(CRM_DB_ENGINE="postgres", CRM_DB_NAME="stg", CRM_DB_HOST="localhost").endswith("prefer"))
        self.assertTrue(read(CRM_DB_ENGINE="postgres", CRM_DB_URL="postgresql://u:p@db.example.com:5432/x").endswith("require"))

    def test_live_settings_work_behind_the_https_proxy(self):
        import os
        import subprocess
        import sys
        from django.conf import settings
        base = {**{k: v for k, v in os.environ.items() if not k.startswith("CRM_")}, "CRM_DB_ENGINE": "", "CRM_DB_URL": "", "CRM_DB_PATH": ""}
        code = ("import crm.settings as s; print(getattr(s, 'SECURE_PROXY_SSL_HEADER', None), s.SECURE_SSL_REDIRECT, s.SESSION_COOKIE_SECURE, "
                "s.CSRF_COOKIE_SECURE, s.X_FRAME_OPTIONS)")
        out = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env={**base, "CRM_DEBUG": "0", "CRM_SECRET_KEY": "k" * 50, "CRM_FIELD_KEY": "0" * 43 + "="},
                             capture_output=True, text=True, timeout=60).stdout.strip()
        self.assertEqual(out, "('HTTP_X_FORWARDED_PROTO', 'https') True True True DENY")
        # with debug off, a weak secret key or a missing field key stops the server from starting at all
        for weak in ({"CRM_SECRET_KEY": "change-me", "CRM_FIELD_KEY": "0" * 43 + "="}, {"CRM_SECRET_KEY": "k" * 50, "CRM_FIELD_KEY": ""}, {"CRM_SECRET_KEY": "", "CRM_FIELD_KEY": ""}):
            done = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env={**base, "CRM_DEBUG": "0", **weak}, capture_output=True, text=True, timeout=60)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("ImproperlyConfigured", done.stderr)


@override_settings(CRM_MT5_FAKE="1")
class ImportedClientTermsTests(TestCase):
    def setUp(self):
        u = U.objects.create_user("imp@x.io", email="imp@x.io", password="Strong-pass-123", first_name="Imran")
        self.c = Client.objects.create(user=u, country="AE", imported_from_mt5=True)
        self.client.force_login(u)

    def test_an_imported_client_must_accept_the_terms_before_anything_else(self):
        for name in ("client_home", "client_money"):
            self.assertRedirects(self.client.get(reverse(name)), reverse("accept_terms"), fetch_redirect_response=False)
        for slug in ("terms", "risk", "privacy"):
            self.assertEqual(self.client.get(reverse("legal_page", args=[slug])).status_code, 200)     # they can read the documents first
        page = self.client.get(reverse("accept_terms"))
        self.assertContains(page, "Client agreement")
        self.client.post(reverse("accept_terms"), {})
        self.c.refresh_from_db()
        self.assertIsNone(self.c.terms_accepted_at)
        self.client.post(reverse("accept_terms"), {"accept": "on"})
        self.c.refresh_from_db()
        self.assertIsNotNone(self.c.terms_accepted_at)
        self.assertEqual(self.client.get(reverse("client_home")).status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action="terms_accepted", client=self.c).exists())

    def test_other_clients_and_staff_are_not_stopped(self):
        other = Client.objects.create(user=U.objects.create_user("o@x.io", password="p" * 12), country="AE")
        self.client.force_login(other.user)
        self.assertEqual(self.client.get(reverse("client_home")).status_code, 200)
        staff = make_owner(U.objects.create_user("st", password="p" * 12, is_staff=True))
        self.client.force_login(staff)
        self.assertNotEqual(self.client.get(reverse("dashboard")).status_code, 302)

    def test_the_staff_client_page_says_where_an_imported_client_came_from(self):
        staff = make_owner(U.objects.create_user("st2", password="p" * 12, is_staff=True))
        self.client.force_login(staff)
        self.assertContains(self.client.get(reverse("staff_client_detail", args=[self.c.pk])), "Imported from MT5, not invited yet")
