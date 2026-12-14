"""Reconciling the CRM's accounts with the MT5 export and deals history: five accounts in each source, one of every kind of difference."""

import csv
import shutil
import tempfile
import zipfile
from io import StringIO
from pathlib import Path
from xml.sax.saxutils import escape

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from clients import reconcile
from clients.models import Client, TradingAccount
from mt5.models import MT5Group

HEAD = ["Login", "Name", "CRM client ID", "Type", "Currency", "Status", "Balance", "Equity", "Closed trades"]
MT5 = [
    [" 1001 ", "All Same", "1", "Real", "USD", "active", "10", "10", "3"],      # in all three sources; spaces around the login
    ["1002", "No Link", "", "Real", "USD", "active", "0", "0", "0"],             # not in the CRM, no client ID, no trades
    ["1003", "Turned Off", "3", "Real", "USD", "disabled", "0", "0", "0"],       # disabled on MT5, active in the CRM, no trades
    ["1004", "Other Money", "4", "Real", "USD", "active", "5", "5", "1"],        # the CRM holds it in another currency
    ["1005", "Quiet One", "5", "Real", "USD", "active", "-7.5", "7", "0"],       # no trades
    ["9001", "Practice", "", "Demo", "USD", "active", "1", "1", "0"],
]
CRM = [(1001, "active", "USD", "live"), (1003, "active", "USD", "live"), (1004, "active", "CNT", "live"), (1005, "active", "USD", "live"),
       (2000, "active", "USD", "live")]                                          # the last one is not on MT5
FOOTER = [["TOTAL", "5 USD account(s)", "", "", "USD"], [], ["Report", "All MT5 accounts, from the CRM"],
          ["Dates", "2026-09-01 to 2026-12-12 (MT5 server days)"]]


def write_accounts(path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([HEAD, *MT5, *FOOTER])


def write_deals(path):
    """A spreadsheet like MT5's: two title rows, the header row, deals from row 4, a total row. Deals for 1001, 1004 and 7777."""
    def row(number, cells):
        inner = "".join(f'<c r="{col}{number}" t="inlineStr"><is><t>{escape(text)}</t></is></c>' for col, text in cells.items())
        return f'<row r="{number}">{inner}</row>'
    rows = [row(1, {"A": "Trades"}), row(2, {"A": "for 'real*'"}), row(3, {"A": "Deal", "E": "Login", "G": "Time", "H": "Type"}),
            row(4, {"E": " 1001 ", "G": "2026.09.02 05:01:02", "H": "sell"}), row(5, {"E": "1004", "G": "2026.10.14 17:00:41", "H": "buy"}),
            row(6, {"E": "7777", "G": "2026.09.20 10:00:00", "H": "buy"}), row(7, {"E": "1005", "G": "2026.09.20 10:00:00", "H": "balance"}),
            row(8, {"A": "Total", "E": ""})]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml",
                   '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + "".join(rows) + "</sheetData></worksheet>")


class ReconcileTests(TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.accounts, self.deals = self.dir / "accounts.csv", self.dir / "deals.xlsx"
        write_accounts(self.accounts)
        write_deals(self.deals)
        group = MT5Group.objects.create(name="real\\T\\T-A", currency="USD")
        for login, status, currency, kind in CRM:
            user = get_user_model().objects.create_user(f"u{login}", password="p" * 12, first_name="Client", last_name=str(login))
            TradingAccount.objects.create(client=Client.objects.create(user=user, country="AE"), login=login, group=group, kind=kind,
                                          currency=currency, status=status, leverage=100)

    def test_the_total_and_footer_rows_are_skipped_and_logins_are_trimmed(self):
        rows, dates = reconcile.read_accounts(self.accounts)
        self.assertEqual([r["Login"] for r in rows], [1001, 1002, 1003, 1004, 1005, 9001])
        self.assertEqual(dates, "2026-09-01 to 2026-12-12 (MT5 server days)")
        self.assertEqual((reconcile.login_of(" 1001\t"), reconcile.login_of("TOTAL"), reconcile.login_of("")), (1001, None, None))
        logins, first, last = reconcile.read_deals(self.deals)
        self.assertEqual((logins, first, last), ({1001, 1004, 7777}, "2026-09-02", "2026-10-14"))     # a balance line is not a trade

    def test_every_kind_of_difference_is_listed_and_the_database_is_only_read(self):
        out = self.dir / "out"
        with CaptureQueriesContext(connection) as queries:
            call_command("reconcile_mt5", accounts=self.accounts, deals=self.deals, out=out, stdout=StringIO())
        self.assertTrue(queries.captured_queries)
        self.assertTrue(all(q["sql"].lstrip().upper().startswith("SELECT") for q in queries.captured_queries))
        with open(out / "differences.csv", encoding="utf-8-sig", newline="") as f:
            found = {}
            for r in csv.DictReader(f):
                found.setdefault(int(r["Check"]), []).append(int(r["Login"]))
        self.assertEqual(found, {2: [2000], 3: [1002], 4: [7777], 5: [1002], 6: [1003], 7: [1002, 1003, 1005], 8: [1003, 1004]})
        self.assertIn(",-7.5,7.0,0,", (out / "differences.csv").read_text(encoding="utf-8-sig"))      # balance, equity, closed trades kept
        report = (out / "reconciliation.md").read_text(encoding="utf-8")
        for text in ("MT5 accounts file 5, CRM 4, Deals file 3", "crm-accounts.csv", "ends on 2026-10-14", "status: MT5 disabled, CRM active",
                     "currency: MT5 USD, CRM CNT"):
            self.assertIn(text, report)
        self.assertTrue((out / "crm-accounts.csv").is_file())

    def test_a_crm_file_can_be_used_and_demo_counts_only_when_asked(self):
        crm = self.dir / "crm.csv"                       # as pasted from the server: a message line first, then the table
        crm.write_text("74 objects imported automatically (use -v 2 for details).\n\nLogin,CRM client ID,Status,Currency,Type,Name\n"
                       " 1001 ,1,active,USD,live,All Same\n9001,9,active,USD,demo,Practice\n", encoding="utf-16")
        accounts, _ = reconcile.read_accounts(self.accounts)
        rows = reconcile.read_crm_csv(crm)
        deals = reconcile.read_deals(self.deals)[0]
        self.assertEqual(reconcile.compare(accounts, rows, deals)["counts"], {"MT5 accounts file": 5, "CRM": 1, "Deals file": 3})
        self.assertEqual(reconcile.compare(accounts, rows, deals, demo=True)["counts"], {"MT5 accounts file": 6, "CRM": 2, "Deals file": 3})
