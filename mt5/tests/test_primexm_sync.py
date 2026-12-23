import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal as D
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from clients.tests import make_owner
from mt5 import primexm_page, primexm_sync
from mt5.models import PrimexmDay, PrimexmExportRow, PrimexmFetch, PrimexmImport, PrimexmPosition, PrimexmRow

ACC = "ACC"
SECRET = "s3cr3t-value-xyz"
ENV = {"PRIMEXM_ACCOUNT": ACC, "PRIMEXM_OPENING": "2026-11-01:49000", "PRIMEXM_OPENING_LABEL": "entered by user; funded 11 Nov 2026", "PRIMEXM_FUNDED_THROUGH": "2026-11-11",
       "PXM_XSERVER_PASSWORD": SECRET}
NOW = datetime(2026, 11, 13, 1, 0, tzinfo=timezone.utc)


def ms(*a):
    return int(datetime(*a, tzinfo=timezone.utc).timestamp() * 1000)


def w(seq, t, source, typ, bal, comment="", c2="", prev=-1):
    """A wallet row as the reader gives it. PrimeXM's Amount is the balance as text, not the change."""
    return {"kind": "wallet", "account": ACC, "seq": seq, "time": t, "source": source, "type": typ, "balance": D(bal), "amount": str(bal), "comment": comment, "comment2": c2, "prev": prev,
            "position_sequence": -1, "currency": "USD"}


def p(seq, t, symbol="XAUUSD", mode=1):
    return {"kind": "position", "account": ACC, "seq": seq, "time": t, "symbol": symbol, "mode": mode, "comment": "#1"}


# 11 Nov: two deposits (1000 + 48000) and a commission; at 22:00 a pl row (seq 7, +4.28) and a swap row (seq 8, -1.5) share a millisecond, so PrimeXM gives only seq 8.
# 12 Nov 22:00: pl row seq 10 (-200 from 4.28). Position rows are the even numbers and 6, 9.
WALLET = [w(1, ms(2026, 11, 11, 11, 20), "USD", 0, "1000", "automatic DEPOSITautomatic DEPOSIT, acc: ACC, amount: 1000.00"),
          w(3, ms(2026, 11, 11, 11, 23), "USD", 5, "999.97", "commission: XAUUSD|CASH_NOTIONAL|4001|", "4001", 1),
          w(5, ms(2026, 11, 11, 11, 27), "USD", 0, "48999.97", "automatic DEPOSITautomatic DEPOSIT, acc: ACC, amount: 48000.00", "", 3),
          w(8, ms(2026, 11, 11, 22, 0), "swap", 1, "-1.5", "swap: GBPUSD|-0.00005", "n/a", -1),
          w(10, ms(2026, 11, 12, 22, 0), "pl", 2, "-195.72", "PnL adjustment: XAUUSD|1.0", "ConvRate 1.0", 7)]
POSITIONS = [p(2, ms(2026, 11, 11, 11, 23)), p(4, ms(2026, 11, 11, 11, 24)), p(6, ms(2026, 11, 11, 22, 0), mode=2), p(9, ms(2026, 11, 12, 22, 0), mode=2)]
LIVE = D("48802.75")           # 48999.97 (cash) - 195.72 (pl) - 1.5 (swap)


class FakeReader:
    def __init__(self, wallet=None, positions=None, live=LIVE, fail=None):
        self.wallet_rows, self.position_rows, self.live, self.fail, self.calls = list(WALLET if wallet is None else wallet), list(POSITIONS if positions is None else positions), live, fail, []

    def account(self, name):
        self.calls.append("account")
        if self.fail:
            raise primexm_sync.PrimexmError(self.fail)
        return {"account": name, "currency": "USD", "balance": self.live, "equity": self.live}

    def wallet(self, name, f, t):
        self.calls.append("wallet")
        return [r for r in self.wallet_rows if f <= r["time"] <= t]

    def positions(self, name, f, t):
        self.calls.append("positions")
        return [r for r in self.position_rows if f <= r["time"] <= t]


HEAD = "Account,Seq,Prev,Time,Wallet,Type,Currency,Balance,Amount,Comment,Comment 2,Position Seq\n"


def export_text(*lines):
    return HEAD + "\n".join(lines) + "\n"


# What the export has that the API hides: pl row 7 (+4.28) shares its millisecond with swap row 8, so the API gives only row 8.
EXPORT = export_text(
    'ACC,1,-1,2026-11-11T11:20:00.157Z,USD,API,USD,1000,1000,"automatic DEPOSITautomatic DEPOSIT, acc: ACC, amount: 1000.00",,-1',
    'ACC,3,1,2026-11-11T11:23:00.000Z,USD,COMMISSION,USD,999.97,-0.03,commission: XAUUSD|CASH_NOTIONAL|4001|,4001,-1',
    'ACC,5,3,2026-11-11T11:27:00.000Z,USD,API,USD,48999.97,48000,"automatic DEPOSITautomatic DEPOSIT, acc: ACC, amount: 48000.00",,-1',
    'ACC,7,-1,2026-11-11T22:00:00.000Z,pl,PL,USD,4.28,4.28,PnL adjustment: XAUUSD|1.0,ConvRate 1.0,6',
    'ACC,8,-1,2026-11-11T22:00:00.000Z,swap,SWAP,USD,-1.5,-1.5,swap: GBPUSD|-0.00005,n/a,6',
    'ACC,10,7,2026-11-12T22:00:00.000Z,pl,PL,USD,-195.72,-200,PnL adjustment: XAUUSD|1.0,ConvRate 1.0,9')
FIXTURE = Path(__file__).parent / "fixtures" / "primexm_export_866.csv"
FIXTURE_ENV = dict(ENV, PRIMEXM_ACCOUNT="B2BSTGlobalMarkets", PRIMEXM_OPENING="2026-09-01:49886.56")


class InboxCase(TestCase):
    """A throw-away inbox folder for each test."""

    def go(self, kind="daily", reader=None, now=NOW, drop=True):
        """A run with the small export in the inbox (a file already imported is moved to done as a duplicate)."""
        if drop:
            self.drop(EXPORT, name=f"export {now:%d %H}.csv")
        return self.run_job(kind, reader=reader, now=now)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.inbox = Path(tmp.name) / "inbox"

    def drop(self, text, name="export.csv"):
        self.inbox.mkdir(parents=True, exist_ok=True)
        (self.inbox / name).write_bytes(text.encode("utf-8"))

    def run_job(self, kind="daily", reader=None, now=NOW, environ=None):
        return primexm_sync.run(kind, reader=reader or FakeReader(), now=now, environ=ENV if environ is None else environ, inbox=self.inbox)

    def day(self, y, m, d):
        return PrimexmDay.objects.get(day=datetime(y, m, d).date())


def owner_client(testcase):
    testcase.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))


def ps_cents(v):
    return D(v).quantize(D("0.01"))


class ExportIsTheSource(InboxCase):
    def test_the_split_of_each_day_comes_from_the_export_rows_and_the_files_are_moved_to_done(self):
        self.drop(EXPORT)
        f = self.run_job()
        self.assertTrue(f.ok, f.error)
        d11, d12 = self.day(2026, 11, 11), self.day(2026, 11, 12)
        self.assertEqual((d11.in_opening, d11.commission, d11.pnl, d11.swap, d11.deposits, d11.withdrawals), (D("49000"), D("-0.03"), D("4.28"), D("-1.5"), 0, 0))
        self.assertEqual((d12.pnl, d12.closing), (D("-200"), D("48802.75")))
        self.assertEqual(sorted(p.name for p in (self.inbox / "done").iterdir()), ["export.csv"])
        self.assertEqual(list(self.inbox.glob("*.csv")), [])
        self.assertEqual((f.summary["inbox"]["files"], PrimexmExportRow.objects.count(), PrimexmImport.objects.get().rows), (["export.csv"], 6, 6))

    def test_the_opening_is_a_setting_not_part_of_the_code(self):
        self.drop(EXPORT)
        f = self.run_job()
        self.assertEqual((f.summary["opening"], f.summary["opening_title"]), ("49000", "Opening as of 1 Nov 2026 (entered by user; funded 11 Nov 2026)"))
        other = dict(ENV, PRIMEXM_OPENING="2026-11-01:50000", PRIMEXM_OPENING_LABEL="typed by the owner")
        g = self.run_job("manual", environ=other)
        self.assertEqual(self.day(2026, 11, 12).closing, D("49802.75"))
        self.assertIn("typed by the owner", g.summary["opening_title"])

    def test_without_the_opening_setting_the_run_fails_and_says_which_setting(self):
        self.drop(EXPORT)
        f = self.run_job(environ={})
        self.assertFalse(f.ok)
        self.assertIn("PRIMEXM_OPENING", f.error)
        self.assertEqual(PrimexmExportRow.objects.count(), 0)
        self.assertTrue((self.inbox / "export.csv").exists())        # nothing was imported, the file waits

    def test_the_automatic_deposit_flag_the_compensation_line_and_withdrawals(self):
        more = EXPORT.rstrip("\n") + "\n" + "\n".join([
            'ACC,12,10,2026-11-12T23:00:00.000Z,pl,API,USD,-71.09,124.63,PnL compensation,n/a,-1',
            'ACC,13,5,2026-11-12T23:30:00.000Z,USD,API,USD,48899.97,-100,"automatic WITHDRAWAL, acc: ACC, amount: 100.00",,-1']) + "\n"
        self.drop(more)
        f = self.run_job(reader=FakeReader(live=D("48827.38")))
        t = {k: D(v) for k, v in f.summary["totals"].items()}
        self.assertEqual((t["compensation"], t["deposit"], t["withdrawal"]), (D("124.63"), 0, D("-100")))      # compensation is never a deposit
        self.assertIn("automatic DEPOSIT", "\n".join(f.summary["flags"]))
        self.assertEqual(self.day(2026, 11, 12).withdrawals, D("-100"))
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        self.assertContains(page, "PnL compensation")
        self.assertContains(page, "automatic DEPOSIT")

    def test_a_corrected_export_replaces_the_rows_it_repeats(self):
        self.drop(EXPORT)
        self.run_job()
        self.drop(EXPORT.replace("999.97,-0.03", "999.90,-0.10").replace("48999.97", "48999.90"), name="late.csv")
        self.run_job("daily", now=NOW.replace(hour=2))
        self.assertEqual(PrimexmExportRow.objects.get(seq=3).amount, D("-0.10"))
        self.assertEqual((PrimexmExportRow.objects.count(), PrimexmImport.objects.count(), self.day(2026, 11, 11).commission), (6, 2, D("-0.10")))


class SameFileTwice(InboxCase):
    def test_the_same_content_is_not_imported_twice_and_no_day_changes(self):
        self.drop(EXPORT)
        self.run_job()
        rows = list(PrimexmExportRow.objects.values_list("seq", "amount", "balance"))
        days = list(PrimexmDay.objects.values_list("day", "opening", "closing", "pnl", "swap", "commission", "status"))
        self.drop(EXPORT, name="the same again, other name.csv")
        f = self.run_job("daily", now=NOW.replace(hour=2))
        self.assertEqual(f.summary["inbox"]["duplicates"], ["the same again, other name.csv"])
        self.assertEqual((f.summary["inbox"]["files"], f.summary["inbox"]["new_rows"]), ([], 0))
        self.assertEqual(list(PrimexmExportRow.objects.values_list("seq", "amount", "balance")), rows)
        self.assertEqual(list(PrimexmDay.objects.values_list("day", "opening", "closing", "pnl", "swap", "commission", "status")), days)
        self.assertEqual(PrimexmImport.objects.count(), 1)
        self.assertEqual(list(self.inbox.glob("*.csv")), [])                  # moved to done, not left behind
        self.assertEqual(PrimexmImport.objects.get().sha256, hashlib.sha256(EXPORT.encode()).hexdigest())

    def test_the_866_row_export_twice(self):
        text = FIXTURE.read_text(encoding="utf-8")
        self.drop(text)
        reader = FakeReader(wallet=[], positions=[], live=D("43237.412319649993"))
        first = self.run_job(reader=reader, environ=FIXTURE_ENV)
        self.assertEqual((PrimexmExportRow.objects.count(), PrimexmImport.objects.get().rows), (866, 866))
        cols = ("day", "opening", "closing", "pnl", "swap", "commission", "compensation", "status")
        before = list(PrimexmDay.objects.values_list(*cols))
        self.drop(text, name="again.csv")
        second = self.run_job("daily", reader=reader, now=NOW.replace(hour=2), environ=FIXTURE_ENV)
        self.assertEqual(second.summary["inbox"]["new_rows"], 0)
        self.assertEqual(PrimexmExportRow.objects.count(), 866)
        self.assertEqual(list(PrimexmDay.objects.values_list(*cols)), before)
        self.assertTrue(first.ok and second.ok)

    def test_18_dec_swap_is_minus_057_and_the_closing_is_43237_41_as_the_page_shows_it(self):
        self.drop(FIXTURE.read_text(encoding="utf-8"))
        f = self.run_job(reader=FakeReader(wallet=[], positions=[], live=D("43237.412319649993")), environ=FIXTURE_ENV)
        self.assertTrue(f.ok, f.error)
        day = self.day(2026, 12, 18)
        self.assertEqual((ps_cents(day.swap), ps_cents(day.closing), ps_cents(day.pnl), ps_cents(day.commission), day.status), (D("-0.57"), D("43237.41"), D("3084.09"), D("-25.78"), "ok"))
        self.assertEqual(ps_cents(self.day(2026, 11, 27).compensation), D("124.63"))
        self.assertEqual(f.reconciles, True)
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        row = re.search(r"<tr[^>]*><td[^>]*>2026-12-18</td>.*?</tr>", page.content.decode(), re.S).group(0)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row))
        self.assertIn("-0.57", text)
        self.assertIn("43,237.41", text)
        self.assertIn("OK", text)


class ApiOnlyChecksTheBalance(InboxCase):
    def test_the_last_day_is_checked_against_the_api_balance_and_others_say_when_the_api_cannot_confirm(self):
        self.drop(EXPORT)
        f = self.run_job()
        self.assertEqual(self.day(2026, 11, 12).status, "ok")
        self.assertEqual(self.day(2026, 11, 12).api_closing, LIVE)
        self.assertEqual(self.day(2026, 11, 11).status, "api_unconfirmed")        # the API hides the pl row of that day: it cannot say, and it is not marked OK
        self.assertTrue(f.reconciles)

    def test_a_difference_over_5_cents_shows_does_not_reconcile_for_that_day_and_is_not_plugged(self):
        self.drop(EXPORT)
        f = self.run_job(reader=FakeReader(live=LIVE + D("10.00")))
        self.assertEqual(self.day(2026, 11, 12).status, "mismatch")
        self.assertEqual(self.day(2026, 11, 12).closing, D("48802.75"))            # the export's closing, not the API's
        self.assertFalse(f.reconciles)
        self.assertEqual(f.difference, D("-10.00"))
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        self.assertContains(page, "DOES NOT RECONCILE")
        self.assertContains(page, "primexm-mismatch")

    def test_an_api_row_that_is_not_the_same_in_the_export_marks_the_day_does_not_reconcile(self):
        self.drop(EXPORT.replace("999.97,-0.03", "999.90,-0.10").replace("48999.97", "48999.90"))       # the file was edited: row 3 says 999.90, the API says 999.97
        self.run_job()
        d = self.day(2026, 11, 11)
        self.assertEqual(d.status, "mismatch")
        self.assertIn("API rows are not the same in the export", d.note)

    def test_days_the_api_cannot_confirm_say_how_many_of_its_rows_agree(self):
        self.drop(EXPORT)
        self.run_job()
        self.assertEqual(self.day(2026, 11, 11).note, "4 of 4 API rows agree with the export")

    def test_cents_off_still_reconciles(self):
        self.drop(EXPORT)
        self.assertTrue(self.run_job(reader=FakeReader(live=LIVE + D("0.04"))).reconciles)


class ExportMissing(InboxCase):
    def api_with_a_day_the_export_lacks(self):
        wallet = WALLET + [w(12, ms(2026, 11, 13, 9, 0), "USD", 5, "48999.50", "commission: EURUSD|CASH_NOTIONAL|4002|", "4002", 5)]
        return FakeReader(wallet=wallet, positions=POSITIONS + [p(11, ms(2026, 11, 13, 9, 0))], live=D("48802.28"))

    def test_a_day_with_activity_but_no_export_is_built_from_the_api_rows_and_marked_so(self):
        self.drop(EXPORT)
        f = self.run_job(reader=self.api_with_a_day_the_export_lacks(), now=NOW.replace(day=14))
        day = self.day(2026, 11, 13)
        self.assertEqual((day.status, day.has_export), ("api_only", False))
        self.assertEqual((day.commission, day.closing), (D("-0.47"), D("48802.28")))         # PrimeXM's own row, not a guess; the closing is PrimeXM's balance
        self.assertEqual((f.summary["missing_days"], f.summary["api_days"]), ([], ["2026-11-13"]))
        self.assertEqual(f.reconciles, True)
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        row = re.search(r"<tr[^>]*><td[^>]*>2026-11-13</td>.*?</tr>", page.content.decode(), re.S).group(0)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row))
        self.assertIn("from PrimeXM API rows", text)
        self.assertNotIn("EXPORT MISSING", text)
        self.assertEqual(page.context["primexm"]["status"], "ok")
        self.assertContains(page, "primexm-api-days")
        self.assertNotContains(page, "primexm-export-missing")

    def test_a_row_the_api_hides_but_the_export_has_is_not_counted_twice(self):
        # export has the pl row seq 10 (12 Nov); the API does not give it, but its later pl row (seq 12) names it as the row before
        self.drop(EXPORT)
        wallet = [r for r in WALLET if r["seq"] != 10] + [w(12, ms(2026, 11, 13, 22, 0), "pl", 2, "-300", "PnL adjustment: XAUUSD|1.0", "ConvRate 1.0", 10)]
        reader = FakeReader(wallet=wallet, positions=POSITIONS + [p(11, ms(2026, 11, 13, 22, 0), mode=2)], live=D("48698.47"))
        f = self.run_job(reader=reader, now=NOW.replace(day=15))
        day = self.day(2026, 11, 13)
        self.assertEqual((day.status, day.pnl), ("api_only", D("-104.28")))              # -300 minus the -195.72 the export already counted
        self.assertEqual((day.closing, f.summary["bad_days"], f.reconciles), (D("48698.47"), [], True))

    def test_api_rows_that_do_not_add_up_to_the_balance_are_marked_not_reconciling(self):
        self.drop(EXPORT)
        self.run_job(reader=self.api_with_a_day_the_export_lacks(), now=NOW.replace(day=14))
        reader = self.api_with_a_day_the_export_lacks()
        reader.live = D("48700.00")                                   # PrimeXM says another balance than its rows add up to
        f = self.run_job(reader=reader, now=NOW.replace(day=14, hour=4))
        self.assertEqual(self.day(2026, 11, 13).status, "mismatch")
        self.assertIn("2026-11-13", f.summary["bad_days"])

    def test_dropping_the_missing_export_later_fills_the_day(self):
        self.drop(EXPORT)
        reader = self.api_with_a_day_the_export_lacks()
        self.run_job(reader=reader, now=NOW.replace(day=14))
        self.drop(export_text('ACC,12,5,2026-11-13T09:00:00.000Z,USD,COMMISSION,USD,48999.50,-0.47,commission: EURUSD|CASH_NOTIONAL|4002|,4002,-1'), name="13 Nov.csv")
        f = self.run_job(reader=reader, now=NOW.replace(day=14, hour=4))
        self.assertEqual(self.day(2026, 11, 13).status, "ok")
        self.assertEqual((self.day(2026, 11, 13).commission, f.summary["missing_days"]), (D("-0.47"), []))

    def test_no_export_at_all_means_the_days_with_activity_come_from_the_api_rows(self):
        f = self.run_job(reader=FakeReader())
        self.assertTrue(f.ok, f.error)
        self.assertFalse(PrimexmDay.objects.filter(status="missing").exists())
        self.assertTrue(PrimexmDay.objects.filter(status="api_only").exists())
        self.assertFalse(PrimexmDay.objects.filter(has_export=True).exclude(status="no_activity").exists())


class Inbox(InboxCase):
    def test_an_empty_inbox_is_noted_in_the_log_and_the_command_output_and_on_the_page(self):
        with self.assertLogs("mt5.primexm", level="WARNING") as logs:
            f = self.run_job()
        self.assertTrue(f.summary["inbox"]["empty"])
        self.assertIn("inbox is empty", logs.output[0])
        out = StringIO()
        with mock.patch.object(primexm_sync, "Reader", return_value=FakeReader()), mock.patch.dict("os.environ", ENV), mock.patch.object(primexm_sync, "inbox_dir", return_value=self.inbox):
            call_command("primexm_sync", "--kind", "daily", stdout=out)
        self.assertIn("NOTE: the inbox is empty, no PrimeXM export arrived", out.getvalue())
        owner_client(self)
        self.assertContains(self.client.get(reverse("lp_statement")), "The inbox was empty at the last run")

    def test_a_file_that_cannot_be_read_stays_in_the_inbox_and_is_reported(self):
        self.drop("this,is,not\nan,export,file\n", name="bad.csv")
        self.drop(EXPORT.replace("ACC,", "OTHER,"), name="other account.csv")
        self.drop(EXPORT, name="good.csv")
        f = self.run_job()
        self.assertEqual(f.summary["inbox"]["files"], ["good.csv"])
        self.assertEqual(sorted(p.name for p in self.inbox.glob("*.csv")), ["bad.csv", "other account.csv"])
        errors = " ".join(f.summary["inbox"]["errors"])
        self.assertIn("bad.csv", errors)
        self.assertIn("another account", errors)
        owner_client(self)
        self.assertContains(self.client.get(reverse("lp_statement")), "Export not imported")

    def test_the_header_of_the_real_export_is_accepted(self):
        self.drop(FIXTURE.read_text(encoding="utf-8"))
        info = primexm_sync.import_inbox("B2BSTGlobalMarkets", self.inbox, NOW)
        self.assertEqual((info["files"], info["new_rows"], info["errors"]), (["export.csv"], 866, []))


class ApiRowsStillIdempotent(InboxCase):
    def test_a_second_run_adds_no_api_rows(self):
        self.drop(EXPORT)
        first = self.run_job()
        second = self.run_job("daily", now=NOW.replace(hour=2))
        self.assertEqual((first.wallet_added, first.position_added, second.wallet_added, second.position_added), (5, 4, 0, 0))
        self.assertEqual((PrimexmRow.objects.count(), PrimexmPosition.objects.count()), (5, 4))

    def test_a_daily_run_asks_only_from_two_days_before_the_newest_api_row(self):
        self.drop(EXPORT)
        self.run_job()
        f = self.run_job(now=datetime(2026, 11, 20, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(f.window_from, datetime(2026, 11, 10, 22, 0, tzinfo=timezone.utc))

    def test_the_weekly_run_replaces_the_last_14_days_of_api_rows_but_never_the_export(self):
        self.drop(EXPORT)
        self.run_job()
        PrimexmRow.objects.filter(seq=3).update(comment="changed late")
        PrimexmRow.objects.create(account=ACC, seq=99, time=datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc), wallet="USD", type="API", balance=D("1"), amount=D("1"))
        f = self.run_job("weekly")
        self.assertTrue(f.ok, f.error)
        self.assertEqual(PrimexmRow.objects.get(seq=3).comment, "commission: XAUUSD|CASH_NOTIONAL|4001|")
        self.assertFalse(PrimexmRow.objects.filter(seq=99).exists())
        self.assertEqual(PrimexmExportRow.objects.count(), 6)


class Failures(InboxCase):
    def test_a_failed_fetch_keeps_the_last_good_data_and_the_page_shows_the_error(self):
        self.go()
        rows = list(PrimexmRow.objects.values_list("seq", "amount"))
        days = list(PrimexmDay.objects.values_list("day", "closing"))
        bad = self.go(reader=FakeReader(fail=f"could not connect to the broker with {SECRET}"), now=NOW.replace(day=14, hour=3))
        self.assertFalse(bad.ok)
        self.assertIn("could not connect", bad.error)
        self.assertNotIn(SECRET, bad.error)                             # settings never reach the log, the database or the page
        self.assertEqual(list(PrimexmRow.objects.values_list("seq", "amount")), rows)
        self.assertEqual(list(PrimexmDay.objects.values_list("day", "closing")), days)
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        self.assertContains(page, "The last fetch failed")
        self.assertContains(page, "could not connect")
        self.assertNotContains(page, SECRET)
        self.assertContains(page, "FAILED")
        self.assertContains(page, "2026-11-12")                          # the last good days are still there
        shown = {d.day for d in page.context["primexm"]["days"]}
        self.assertEqual(shown, {d for d, _ in days})                    # no day was added and no day is shown as zero

    def test_the_error_goes_to_the_job_log(self):
        with self.assertLogs("mt5.primexm", level="ERROR") as logs:
            self.go(reader=FakeReader(fail="the broker did not answer"))
        self.assertIn("the broker did not answer", logs.output[0])

    def test_a_run_that_stops_half_way_changes_nothing(self):
        self.go()
        before = list(PrimexmRow.objects.values_list("seq", "amount"))
        with mock.patch.object(primexm_sync, "rebuild", side_effect=RuntimeError("database trouble")):
            f = self.go("weekly", now=NOW.replace(day=14, hour=3))
        self.assertFalse(f.ok)
        self.assertEqual(list(PrimexmRow.objects.values_list("seq", "amount")), before)    # the weekly delete was rolled back

    def test_three_days_of_failures_in_a_row_make_it_stale(self):
        self.go()
        for day in (14, 15):
            self.go(reader=FakeReader(fail="down"), now=NOW.replace(day=day, hour=3))
        self.assertFalse(primexm_sync.stale(ACC))
        self.go(reader=FakeReader(fail="down"), now=NOW.replace(day=16, hour=3))
        self.assertTrue(primexm_sync.stale(ACC))
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        self.assertContains(page, "STALE")
        self.assertEqual(page.context["primexm"]["status"], "stale")

    def test_a_good_fetch_ends_the_stale_state(self):
        self.go()
        for day in (14, 15, 16):
            self.go(reader=FakeReader(fail="down"), now=NOW.replace(day=day, hour=3))
        self.assertTrue(primexm_sync.stale(ACC))
        self.go(now=NOW.replace(day=17, hour=3))
        self.assertFalse(primexm_sync.stale(ACC))

    def test_the_first_run_failing_leaves_no_zero_days(self):
        self.go(reader=FakeReader(fail="down"), drop=False)
        self.assertEqual(PrimexmDay.objects.count(), 0)
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        self.assertContains(page, "The last fetch failed")
        self.assertContains(page, "No PrimeXM data has been fetched yet")

    def test_the_command_exits_with_an_error_when_the_fetch_fails(self):
        with mock.patch.object(primexm_sync, "Reader", side_effect=primexm_sync.PrimexmError("reader missing")), self.assertRaises(SystemExit) as ctx:
            call_command("primexm_sync", "--kind", "daily", stdout=StringIO())
        self.assertEqual(ctx.exception.code, 1)


class PageReadsOnlyTheDatabase(InboxCase):
    def test_the_page_never_calls_primexm(self):
        self.go()
        owner_client(self)

        def boom(*a, **k):
            raise AssertionError("the page called PrimeXM")

        with mock.patch.object(subprocess, "run", boom), mock.patch.object(subprocess, "Popen", boom), mock.patch.object(primexm_sync.Reader, "_run", boom), \
                mock.patch.object(primexm_sync, "run", boom), mock.patch.object(primexm_sync, "import_inbox", boom), mock.patch.object(primexm_sync, "rebuild", boom):
            page = self.client.get(reverse("lp_statement"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "PrimeXM B2B")
        self.assertContains(page, "Opening as of 1 Nov 2026 (entered by user; funded 11 Nov 2026)")
        self.assertContains(page, "OK")
        self.assertContains(page, "Last successful fetch")
        self.assertContains(page, "automatic DEPOSIT")
        self.assertContains(page, "PnL compensation")

    def test_the_page_module_does_not_import_the_fetch_code(self):
        import inspect
        source = inspect.getsource(primexm_page)
        self.assertNotIn("primexm_sync", source.replace("mt5/primexm_sync.py", ""))
        self.assertNotIn("subprocess", source)
        self.assertNotIn("environ", source)

    def test_before_the_migration_the_page_says_so_instead_of_failing(self):
        owner_client(self)
        with mock.patch("mt5.primexm_page.connection.introspection.table_names", return_value=["mt5_lpsnapshot"]):
            page = self.client.get(reverse("lp_statement"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "manage.py migrate")

    def test_no_data_yet_shows_no_panel(self):
        owner_client(self)
        self.assertIsNone(self.client.get(reverse("lp_statement")).context["primexm"])


class Secrets(InboxCase):
    def test_scrub_removes_setting_values_but_keeps_the_statement_settings_readable(self):
        text = primexm_sync.scrub(f"login with {SECRET} failed, account ACC", ENV)
        self.assertNotIn(SECRET, text)
        self.assertIn("ACC", text)

    def test_nothing_in_the_database_holds_a_setting_value(self):
        self.go(reader=FakeReader(fail=f"broker refused {SECRET}"))
        self.go()
        dump = " ".join(str(v) for f in PrimexmFetch.objects.values() for v in f.values())
        self.assertNotIn(SECRET, dump)

    def test_the_reader_is_given_only_the_path_of_the_env_file(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return mock.Mock(returncode=0, stdout='{"kind":"account","account":"ACC","balance":1.5}\n', stderr="")

        with mock.patch("mt5.primexm_sync.subprocess.run", fake_run), mock.patch("mt5.primexm_sync.Path.exists", return_value=True):
            got = primexm_sync.Reader(exe="reader.exe", env_file="C:/crm/.env", environ=ENV).account("ACC")
        self.assertEqual(seen["cmd"], ["reader.exe", "--env", "C:/crm/.env", "accounts"])
        self.assertEqual(got["balance"], D("1.5"))


class InTheCoverageTable(InboxCase):
    """The PrimeXM B2B account is a line of the "What we pay the liquidity provider" table next to the MT5 coverage accounts, and is in its totals."""

    PERIOD = (datetime(2026, 11, 1).date(), datetime(2026, 11, 12).date())

    def costs(self):
        from clients import views_staff
        mt5 = {"ok": True, "name": "LUNARO STG", "login": 2318, "currency": "USD", "stale": False, "excluded": 0, "opening_balance": 100.0, "closing_balance": 90.0, "deposits": 0.0, "withdrawals": 0.0,
               "gross_profit": -10.0, "swap": 0.0, "commission": 0.0, "fees": 0.0, "other": 0.0, "net_result": -10.0, "closed_trades": 1, "closed_lots": 1.0, "equity": None, "floating": None,
               "positions_count": None, "positions_lots": None}
        res = {"rows": [mt5], "totals": {}}
        with mock.patch("mt5.coverage_eod.period_figures", return_value=res):
            return views_staff._lp_costs(self.PERIOD)

    def test_the_b2b_line_has_the_figures_of_the_export_and_is_in_the_totals(self):
        self.drop(EXPORT)
        self.run_job()
        res = self.costs()
        b2b = [r for r in res["rows"] if r["name"] == "PrimeXM B2B"][0]
        self.assertEqual((b2b["opening_balance"], b2b["deposits"], b2b["withdrawals"], b2b["gross_profit"], b2b["swap"], b2b["commission"], b2b["closing_balance"], b2b["gap"]),
                         (49000.0, 0.0, 0.0, -195.72, -1.5, -0.03, 48802.75, 0.0))
        self.assertEqual((res["totals"]["accounts"], res["totals"]["closing_balance"], res["totals"]["gap"]), (2, 48892.75, 0.0))

    def test_a_day_without_an_export_is_in_the_line_from_the_api_rows_with_a_note(self):
        self.drop(EXPORT)
        FakeApi = ExportMissing.api_with_a_day_the_export_lacks
        self.run_job(reader=FakeApi(self), now=NOW.replace(day=14))
        self.PERIOD = (datetime(2026, 11, 1).date(), datetime(2026, 11, 14).date())
        b2b = [r for r in self.costs()["rows"] if r["name"] == "PrimeXM B2B"][0]
        self.assertTrue(b2b["ok"])
        self.assertEqual((b2b["commission"], b2b["closing_balance"]), (-0.5, 48802.28))
        self.assertIn("PrimeXM API rows", b2b["note"])

    def test_no_line_when_primexm_has_no_day_in_the_dates(self):
        self.drop(EXPORT)
        self.run_job()
        self.PERIOD = (datetime(2026, 9, 1).date(), datetime(2026, 10, 1).date())
        self.assertEqual([r["name"] for r in self.costs()["rows"]], ["LUNARO STG"])
