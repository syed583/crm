"""End-to-end check of the live CRM, from the inside, reading only (except two temporary test users).

    manage.py live_check              # run everything; the test users are deleted at the end
    manage.py live_check --keep       # keep the two test users, switched off (inactive), to look at later

What it does:
1. Makes a test staff user (role Sales) and a test client user, each with an email and a long random password that is
   never shown, and logs in as each with that email and password (plus a temporary Owner login for the page check).
2. Access rules: the client can open the client pages, cannot open staff pages, and cannot open another client's account;
   the Sales user can open the staff pages of their role and is refused the Owner, money and settings pages.
3. Opens every page of the admin panel as the Owner and reports any that fail or are slow.
4. Compares the CRM's numbers with MT5 (read only): balance, equity and credit of every account, and the group list.
5. Data leak check: every page the three users saw is searched for the server's real keys, tokens and passwords (taken from
   .env, never printed), database links, API tokens, private keys and card numbers.

It prints counts, page names and OK or FAILED, never a password, key, link or client detail.
"""

from __future__ import annotations

import os
import re
import secrets
import time

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.test import Client as Browser
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.utils import timezone

SKIP = re.compile(r"logout|notify|webhook|^api|json|export|csv|download|face_check|delete|reset|run_|import|invite|claim|picture|"
                  r"password|register|accept_terms|post_login|login|twofactor|telegram_status|partner_join|partner_login|legal_page|"
                  r"file_download|proof|document|statement_pdf", re.I)
MUST_REFUSE_FOR_SALES = ("settings_general", "staff_users", "gateways", "sumsub_settings", "ib_plans", "staff_ib_payouts", "live_pnl")
STAFF_SAMPLE_FOR_CLIENT = ("dashboard", "staff_clients", "staff_transactions", "settings_general", "staff_mt5_users", "group_mapping")


def _pages():
    """Every named page without parameters, with its address."""
    out = []

    def walk(patterns, prefix=""):
        for p in patterns:
            if isinstance(p, URLResolver):
                if str(p.pattern).startswith("admin/"):
                    continue
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern) and p.name and not p.pattern.regex.groupindex and "<" not in str(p.pattern):
                try:
                    out.append((p.name, reverse(p.name)))
                except Exception:
                    pass
    walk(get_resolver().url_patterns)
    seen, unique = set(), []
    for name, path in out:
        if path not in seen and not SKIP.search(name):
            seen.add(path)
            unique.append((name, path))
    return unique


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for d in reversed(digits):
        n = int(d) * (2 if alt else 1)
        total += n - 9 if n > 9 else n
        alt = not alt
    return total % 10 == 0


class Command(BaseCommand):
    help = "End-to-end live check: test logins, access rules, every admin page, numbers against MT5, data leak scan."

    def add_arguments(self, parser):
        parser.add_argument("--keep", action="store_true", help="keep the test users (switched off) instead of deleting them")
        parser.add_argument("--skip-mt5", action="store_true", help="do not read MT5")

    def say(self, text, ok=None):
        mark = "" if ok is None else ("OK      " if ok else "FAILED  ")
        self.stdout.write(mark + (text.strip() if mark else text))
        if ok is False:
            self.failures += 1

    def handle(self, *args, **opts):
        from clients.models import Client, TradingAccount
        from core.models import ROLE_SALES, TwoFactor, ensure_roles
        self.failures = 0
        U = get_user_model()
        tag = secrets.token_hex(3)
        pw = secrets.token_urlsafe(24)            # never shown; only used to log in below
        ensure_roles()
        made = []
        bodies: dict[str, bytes] = {}
        try:
            owner = U.objects.create_user(f"livecheck-owner-{tag}", email=f"livecheck-owner-{tag}@example.invalid", password=pw,
                                          is_staff=True, is_superuser=True, first_name="Live", last_name="Check Owner")
            staff = U.objects.create_user(f"livecheck-staff-{tag}@example.invalid", email=f"livecheck-staff-{tag}@example.invalid",
                                          password=pw, is_staff=True, first_name="Live", last_name="Check Staff")
            staff.groups.add(Group.objects.get(name=ROLE_SALES))
            cu = U.objects.create_user(f"livecheck-client-{tag}@example.invalid", email=f"livecheck-client-{tag}@example.invalid",
                                       password=pw, first_name="Live", last_name="Check Client")
            made = [owner, staff, cu]
            for u in (owner, staff):
                TwoFactor.objects.create(user=u, secret=secrets.token_hex(10).upper(), confirmed_at=timezone.now())
            client = Client.objects.create(user=cu, country="United Kingdom", terms_accepted_at=timezone.now())
            self.say("1. test users made: 1 Sales staff, 1 client (and a temporary Owner for the page check); emails end in @example.invalid")

            from django.conf import settings
            host = next((h for h in settings.ALLOWED_HOSTS if h and not h.startswith(".") and h != "*"), "localhost")
            browsers = {}
            for label, user in (("owner", owner), ("staff", staff), ("client", cu)):
                b = Browser(HTTP_HOST=host, raise_request_exception=False)
                ok = b.login(username=user.username, password=pw)
                self.say(f"   {label} logs in with email/username and password", ok)
                if user.is_staff:
                    s = b.session
                    s["otp_verified"] = True          # the two-factor step, done for the test users only
                    s.save()
                browsers[label] = b

            def get(label, path):
                t = time.time()
                r = browsers[label].get(path, secure=True)
                bodies[f"{label} {path}"] = r.content if hasattr(r, "content") else b"".join(r.streaming_content)
                return r.status_code, time.time() - t

            pages = _pages()
            client_pages = [(n, p) for n, p in pages if n.startswith(("client_", "partner_home"))]
            staff_pages = [(n, p) for n, p in pages if (n, p) not in client_pages]

            # 2. access rules
            self.say("2. access rules")
            bad = [n for n, p in client_pages if get("client", p)[0] >= 500]
            self.say(f"   client opens their {len(client_pages)} client pages without error" + (f" (failed: {', '.join(bad)})" if bad else ""), not bad)
            opened = [n for n in STAFF_SAMPLE_FOR_CLIENT if get("client", reverse(n))[0] == 200]
            self.say(f"   client is refused staff pages ({len(STAFF_SAMPLE_FOR_CLIENT)} tried)" + (f": OPENED {', '.join(opened)}" if opened else ""), not opened)
            other = TradingAccount.objects.exclude(client=client).first()
            if other:
                code, _ = get("client", reverse("client_account_detail", args=[other.pk]))
                self.say(f"   client cannot open another client's account (got {code})", code in (302, 403, 404))
            opened = [n for n in MUST_REFUSE_FOR_SALES if get("staff", reverse(n))[0] == 200]
            self.say(f"   Sales is refused Owner, money and settings pages ({len(MUST_REFUSE_FOR_SALES)} tried)" + (f": OPENED {', '.join(opened)}" if opened else ""), not opened)
            allowed = sum(1 for n, p in staff_pages if get("staff", p)[0] == 200)
            self.say(f"   Sales can open {allowed} of {len(staff_pages)} staff pages (the rest are refused by role)")

            # 3. every admin page as the Owner
            self.say("3. every admin page, as the Owner")
            failed, slow = [], []
            for n, p in staff_pages:
                code, took = get("owner", p)
                if code >= 400 and code not in (404, 405):     # 405: a page that only accepts a form, not a visit
                    failed.append(f"{n} ({code})")
                if took > 5:
                    slow.append(f"{n} ({took:.0f}s)")
            self.say(f"   {len(staff_pages) - len(failed)} of {len(staff_pages)} pages open" + (f"; failed: {', '.join(failed)}" if failed else ""), not failed)
            if slow:
                self.say(f"   slow pages (over 5 s): {', '.join(slow)}")

            # 4. numbers against MT5, read only
            self.say("4. CRM numbers against MT5 (read only)")
            if opts["skip_mt5"]:
                self.say("   skipped (--skip-mt5)")
            else:
                self._compare_mt5()

            # 5. data leak scan
            self.say("5. data leak check on every page opened above")
            self._leaks(bodies)
        finally:
            for u in reversed(made):
                try:
                    if opts["keep"]:
                        u.is_active = False
                        u.save(update_fields=["is_active"])
                    else:
                        u.delete()
                except Exception as exc:
                    u.is_active = False
                    u.save(update_fields=["is_active"])
                    self.say(f"could not delete a test user ({type(exc).__name__}); it was switched off instead", False)
            self.say("test users " + ("kept, switched off" if opts["keep"] else "deleted"))
        self.say(f"RESULT: {'all checks passed' if not self.failures else f'{self.failures} check(s) failed'}")

    def _compare_mt5(self):
        from clients.models import TradingAccount
        from mt5.manager_service import ManagerServiceError, get_manager_service
        from mt5.models import ImportRun, MT5Group
        try:
            with get_manager_service() as svc:
                accounts = [a for a in TradingAccount.objects.filter(status="active") if a.backend == svc.backend]
                states = svc.account_states([a.login for a in accounts])
        except ManagerServiceError as exc:
            self.say(f"   could not read MT5: {type(exc).__name__}", False)
            return
        missing = [a.login for a in accounts if a.login not in states]
        bal = sum(1 for a in accounts if a.login in states and abs((a.last_balance or 0) - states[a.login].balance) > 0.01)
        cred = sum(1 for a in accounts if a.login in states and abs((a.last_credit or 0) - states[a.login].credit) > 0.01)
        moved = sum(1 for a in accounts if a.login in states and abs((a.last_equity or 0) - states[a.login].equity) > 0.01)
        self.say(f"   {len(accounts)} CRM accounts read from MT5; {len(missing)} not found on MT5", not missing)
        self.say(f"   balance matches MT5 for {len(accounts) - len(missing) - bal} of {len(accounts) - len(missing)}", bal == 0)
        self.say(f"   credit matches MT5 for {len(accounts) - len(missing) - cred} of {len(accounts) - len(missing)}", cred == 0)
        self.say(f"   equity: {moved} account(s) moved since the last 15-minute refresh (open trades move it; not an error)")
        last = ImportRun.objects.filter(ok=True).first()
        groups = MT5Group.objects.filter(present_in_last_import=True).count()
        if last:
            self.say(f"   groups in the CRM: {groups}; MT5 reported {last.group_count} at the last daily check ({timezone.localtime(last.ran_at):%d %b %H:%M})",
                     groups == last.group_count)
        totals = {"balance": round(sum(s.balance for s in states.values()), 2), "equity": round(sum(s.equity for s in states.values()), 2),
                  "floating P/L": round(sum(s.profit for s in states.values()), 2)}
        self.say("   MT5 totals over the CRM's accounts: " + ", ".join(f"{k} {v:,.2f}" for k, v in totals.items()))

    def _leaks(self, bodies):
        secret_values = {}
        for k, v in os.environ.items():
            if re.search(r"KEY|SECRET|TOKEN|PASSWORD|DB_URL|ACCESS|AGENT_CODE", k) and v and len(v.strip()) >= 8:
                secret_values[k] = v.strip()
        url = os.environ.get("CRM_DB_URL", "")
        m = re.match(r"^\w+://[^:]+:([^@]+)@", url)
        if m and len(m.group(1)) >= 6:
            secret_values["database password"] = m.group(1)
        patterns = {"database link": rb"postgres(ql)?://[^\s\"'<]+:[^\s\"'<]+@", "Sumsub token": rb"\b(sbx|prd):[A-Za-z0-9]{24}\.",
                    "SendGrid key": rb"SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}", "Telegram token": rb"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}",
                    "private key": rb"-----BEGIN [A-Z ]*PRIVATE KEY", "password field filled in": rb"type=\"password\"[^>]*value=\"[^\"]+\""}
        hits = []
        for page, body in bodies.items():
            for name, value in secret_values.items():
                if value.encode() in body:
                    hits.append(f"{name} on {page.split(' ')[0]} page {page.split(' ', 1)[1]}")
            for name, rx in patterns.items():
                if re.search(rx, body):
                    hits.append(f"{name} pattern on {page}")
            if page.startswith("client "):
                for d in re.findall(rb"(?<![\d.])\d{13,19}(?![\d.])", body):
                    if _luhn(d.decode()):
                        hits.append(f"card-like number on {page}")
                        break
        self.say(f"   {len(bodies)} pages searched for {len(secret_values)} real keys/passwords from .env and {len(patterns)} secret patterns"
                 + (f"; FOUND: {'; '.join(sorted(set(hits)))}" if hits else ": nothing found"), not hits)
