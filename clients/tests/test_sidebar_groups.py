"""The staff sidebar keeps the accounting pages and the MT5 pages in their own groups."""

import html as htmllib
import re

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from clients.tests import make_owner


def groups_of(html: str) -> dict:
    """{group heading: [link texts]} of the first sidebar <nav> (the staff menu)."""
    nav = html[html.index("<nav>"):html.index("</nav>")]
    out, name = {}, None
    for m in re.finditer(r'<div class="nav-group">(.*?)</div>|<a [^>]*>(.*?)</a>', nav, re.S):
        if m.group(1) is not None:
            name = m.group(1).strip()
            out[name] = []
        elif name:
            out[name].append(htmllib.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<span class=\"nav-badge\".*?</span>", "", m.group(2)))).strip())
    return out


class OwnerSidebar(TestCase):
    def test_accounting_and_mt5_are_separate_groups_in_a_fixed_order(self):
        self.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))
        g = groups_of(self.client.get(reverse("dashboard")).content.decode())
        self.assertEqual(list(g), ["Overview", "Accounting", "Sales", "Clients", "MT5", "Products", "Admin"])
        self.assertEqual(g["Overview"], ["Dashboard", "Reports", "Team report"])
        self.assertEqual(g["Accounting"], ["Deposits & withdrawals", "Wallets", "LP coverage (EOD)"])          # Settlement and the A / B sheet are added for staff who may settle
        self.assertEqual(g["Clients"], ["Clients", "Trading now", "KYC queue", "Support", "Telegram alerts"])
        self.assertEqual(g["MT5"], ["All MT5 accounts", "Live P/L", "Trade costs", "Bridge (A-book)", "Symbols by group", "MT5 check", "Group mapping", "MT5 groups"])
        self.assertEqual(g["Products"][:3], ["IB partners", "Copy trading", "PAMM"])
        self.assertEqual(g["Admin"], ["Team & access", "Login countries", "Settings", "Database admin"])
