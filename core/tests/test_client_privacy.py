"""No stranger and no other client can reach a client's data, on any page of the site."""

import re
import tempfile
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client as Browser, TestCase, override_settings
from django.urls import get_resolver, reverse

from clients.models import Client, ClientFile, KYCDocument, TradingAccount, Transaction, log
from clients.tests import make_owner
from core.tests.test_access import PASSWORD
from mt5.models import MT5Group
from sales.services import create_lead
from support.models import Ticket

SECRETS = ("victim@secret.io", "Zebulon", "Quartermaine", "+971509998877", "990077123", "SECRET-IBAN", "SECRET-TICKET", "SECRET-DOC")


def every_page():
    """(name, path pattern) for every address the site knows, except Django's own database admin."""
    out = []

    def walk(patterns, prefix=""):
        for p in patterns:
            route = prefix + str(p.pattern)
            if route.startswith("admin/"):
                continue
            walk(p.url_patterns, route) if hasattr(p, "url_patterns") else out.append((p.name, route))
    walk(get_resolver().url_patterns)
    return out


@override_settings(CRM_MT5_FAKE="1", MEDIA_ROOT=tempfile.mkdtemp())
class PrivacyTests(TestCase):
    maxDiff = None

    def setUp(self):
        users = get_user_model().objects
        victim = users.create_user("victim@secret.io", password=PASSWORD, email="victim@secret.io", first_name="Zebulon", last_name="Quartermaine")
        self.victim = Client.objects.create(user=victim, country="AE", phone="+971509998877", kyc_status="approved")
        group = MT5Group.objects.create(name="real\\x", currency="USD")
        self.account = TradingAccount.objects.create(client=self.victim, login=990077123, group=group, kind="live", leverage=100, currency="USD", backend="fake")
        self.tx = Transaction.objects.create(client=self.victim, account=self.account, type="withdrawal", amount=Decimal("77"), method="bank", reference="SECRET-IBAN")
        self.ticket = Ticket.objects.create(client=self.victim, subject="SECRET-TICKET")
        self.doc = KYCDocument.objects.create(client=self.victim, doc_type="passport", original_name="SECRET-DOC.png",
                                              file=SimpleUploadedFile("SECRET-DOC.png", b"\x89PNG\r\n\x1a\nSECRET-DOC"))
        self.file = ClientFile.objects.create(client=self.victim, title="SECRET-DOC", file=SimpleUploadedFile("s.png", b"\x89PNG\r\n\x1a\nSECRET-DOC"),
                                              original_name="s.png", visible_to_client=True)
        log("client_login", actor=victim, client=self.victim, account=self.account, detail="SECRET-DOC")
        create_lead({"first_name": "Zebulon", "email": "victim@secret.io", "client": self.victim}, actor=None, source="test")
        other = users.create_user("other@x.io", password=PASSWORD, email="other@x.io", first_name="Olive")
        self.other = Client.objects.create(user=other, country="AE", kyc_status="approved")

    def numbers(self):
        return [self.victim.pk, self.account.pk, self.account.login, self.tx.pk, self.ticket.pk, self.doc.pk, self.file.pk, 1, 2]

    def paths(self, route):
        found = [""]
        for piece in re.split(r"(<[^>]+>)", route):
            if not piece.startswith("<"):
                found = [f + piece for f in found]
            elif "int:" in piece:
                found = [f + str(n) for f in found for n in dict.fromkeys(self.numbers())]
            else:
                word = {"<str:kind>": ["live", "demo"], "<slug:slug>": ["terms"], "<uidb64>": ["MQ"], "<token>": ["x-y"]}.get(piece, ["1"])
                found = [f + w for f in found for w in word]
        return ["/" + f for f in found]

    def visit(self, browser, who):
        leaks, errors = [], []
        for name, route in every_page():
            if name == "logout":
                continue
            for path in self.paths(route):
                for method in ("get", "post"):
                    response = getattr(browser, method)(path)
                    if response.status_code >= 500:
                        errors.append(f"{who} {method.upper()} {path} -> {response.status_code}")
                        continue
                    body = b"".join(response.streaming_content) if getattr(response, "streaming", False) else response.content
                    seen = [s for s in SECRETS if s.encode() in body]
                    if seen:
                        leaks.append(f"{who} {method.upper()} {path} shows {seen}")
        return leaks, errors

    def assert_clean(self, leaks, errors):
        self.assertEqual(sorted(set(leaks))[:15], [])
        self.assertEqual(sorted(set(errors))[:15], [])

    def untouched(self):
        self.victim.refresh_from_db()
        self.tx.refresh_from_db()
        self.ticket.refresh_from_db()
        self.assertEqual((self.victim.kyc_status, self.tx.status, self.ticket.status, KYCDocument.objects.count(), ClientFile.objects.count(),
                          Transaction.objects.count()), ("approved", "pending", "open", 1, 1, 1))

    def test_a_stranger(self):
        self.assert_clean(*self.visit(Browser(raise_request_exception=False), "stranger"))
        self.untouched()

    def test_another_client(self):
        browser = Browser(raise_request_exception=False)
        browser.force_login(self.other.user)
        self.assert_clean(*self.visit(browser, "other client"))
        self.untouched()

    def test_odd_input_never_breaks_a_client_page(self):
        browser = Browser(raise_request_exception=False)
        browser.force_login(self.other.user)
        pages = [route for _, route in every_page() if route.startswith(("client/", "support/", "partner/", "register", "telegram", "login", "forgot"))
                 and "<" not in route]
        odd = ["", "abc", "-1", "99999999999999999999999", "1e309", "NaN", "'\"<script>x</script>", "x" * 5000, "\x00", "2026-99-99"]
        fields = ["action", "account_id", "amount", "fee", "ratio", "max_lot", "max_drawdown", "strategy_id", "fund_id", "investment_id", "subscription_id",
                  "mapping", "leverage", "method", "reference", "type", "account", "from", "to", "contest_id", "rule_id", "section", "doc_type", "dob",
                  "date_of_birth", "email", "phone", "country", "subject", "body", "category", "name", "code", "chat", "min_investment", "lockin_days",
                  "min_follow_equity", "max_followers", "person_id", "payout_account", "days", "from_date", "page"]
        actions = ["", "follow", "unfollow", "create", "invest", "redeem", "connect", "claim", "join", "deposit", "withdraw", "transfer"]
        errors = []
        for route in pages:
            for value in odd:
                for action in actions if value in ("abc", "-1") else [value]:
                    data = {f: value for f in fields}
                    data["action"] = action
                    for method in ("get", "post"):
                        browser.force_login(self.other.user)
                        response = getattr(browser, method)("/" + route, data)
                        if response.status_code >= 500:
                            kind, why, tb = response.exc_info
                            ours = []
                            while tb:
                                name = tb.tb_frame.f_code.co_filename
                                if "forex-crm" in name and ".venv" not in name and "test_" not in name:
                                    ours.append(f"{name.split('forex-crm')[-1]}:{tb.tb_lineno}")
                                tb = tb.tb_next
                            errors.append(f"/{route} {kind.__name__}: {str(why)[:60]} at {ours[-1] if ours else '?'}")
        self.assertEqual(sorted(set(errors)), [])

    def test_odd_input_never_breaks_an_admin_page(self):
        browser = Browser(raise_request_exception=False)
        boss = make_owner(get_user_model().objects.create_user("boss", password=PASSWORD, is_staff=True))
        pages = [route for _, route in every_page() if not route.startswith(("client/", "partner/", "register", "login", "logout", "forgot", "reset", "account/", "after-login", "api/", "support/tickets"))
                 and "<" not in route]
        odd = ["", "abc", "-1", "99999999999999999999999", "1e309", "NaN", "'\"<script>x</script>", "x" * 5000, "\x00", "2026-99-99"]
        fields = ["action", "account_id", "amount", "fee", "ratio", "max_lot", "max_drawdown", "strategy_id", "fund_id", "investment_id", "subscription_id",
                  "mapping", "leverage", "method", "reference", "type", "account", "from", "to", "contest_id", "rule_id", "section", "doc_type", "dob",
                  "date_of_birth", "email", "phone", "country", "subject", "body", "category", "name", "code", "chat", "min_investment", "lockin_days",
                  "min_follow_equity", "max_followers", "person_id", "payout_account", "days", "from_date", "page", "id", "offer", "user_id", "pk", "stage", "client_id",
                  "group", "symbol", "start", "end", "q", "show", "period", "status", "kind", "lp", "form-TOTAL_FORMS", "form-INITIAL_FORMS", "contest", "plan", "file_id"]
        actions = ["", "create", "delete", "on", "off", "roles", "limits", "reset_2fa", "save", "refresh", "pay", "terms", "approve", "pause", "check", "remove", "import", "claim"]
        errors = []
        for route in pages:
            for value in odd:
                for action in actions if value in ("abc", "-1") else [value]:
                    data = {f: value for f in fields}
                    data["action"] = action
                    for method in ("get", "post"):
                        browser.force_login(boss)
                        response = getattr(browser, method)("/" + route, data)
                        if response.status_code >= 500:
                            kind, why, tb = response.exc_info
                            ours = []
                            while tb:
                                name = tb.tb_frame.f_code.co_filename
                                if "forex-crm" in name and ".venv" not in name and "test_" not in name:
                                    ours.append(f"{name.split('forex-crm')[-1]}:{tb.tb_lineno}")
                                tb = tb.tb_next
                            errors.append(f"/{route} {kind.__name__}: {str(why)[:60]} at {ours[-1] if ours else '?'}")
        self.assertEqual(sorted(set(errors)), [])
