import subprocess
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
from mt5.models import PrimexmDay, PrimexmFetch, PrimexmPosition, PrimexmRow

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


def run(kind="daily", reader=None, now=NOW):
    return primexm_sync.run(kind, reader=reader or FakeReader(), now=now, environ=ENV)


class Mapping(TestCase):
    def test_wallet_rows_are_stored_with_their_own_change_worked_out_from_the_balances(self):
        f = run()
        self.assertTrue(f.ok, f.error)
        rows = {r.seq: r for r in PrimexmRow.objects.all()}
        self.assertEqual({k: v.type for k, v in rows.items()}, {1: "API", 3: "COMMISSION", 5: "API", 8: "SWAP", 10: "PL"})
        self.assertEqual(rows[3].amount, D("-0.03"))                    # 999.97 - 1000, not PrimeXM's "Amount" text (that is the balance)
        self.assertEqual(rows[5].amount, D("48000"))
        self.assertEqual((rows[3].ticket, rows[8].wallet, rows[10].balance), ("4001", "swap", D("-195.72")))
        self.assertEqual(rows[10].hidden_before, 1)                     # its predecessor in the pl wallet is seq 7, which PrimeXM did not give: the change includes it
        self.assertEqual(rows[8].hidden_before, 0)

    def test_the_closing_is_the_opening_plus_every_change_and_matches_the_balance_PrimeXM_reports(self):
        f = run()
        self.assertEqual(f.closing, D("48802.75"))                      # 49000 opening - 0.03 commission - 1.5 swap - 195.72 pl (including the hidden row)
        self.assertEqual(f.difference, 0)
        self.assertTrue(f.reconciles)
        day = PrimexmDay.objects.get(day=datetime(2026, 11, 11).date())
        self.assertEqual((day.opening, day.in_opening, day.commission, day.swap, day.deposits), (D("49000"), D("49000"), D("-0.03"), D("-1.5"), 0))
        self.assertEqual(PrimexmDay.objects.get(day=datetime(2026, 11, 12).date()).merged, 1)

    def test_the_opening_is_a_setting_not_part_of_the_code(self):
        run()
        first = PrimexmFetch.objects.get().summary
        self.assertEqual((first["opening"], first["opening_title"]), ("49000", "Opening as of 1 Nov 2026 (entered by user; funded 11 Nov 2026)"))
        other = dict(ENV, PRIMEXM_OPENING="2026-11-01:50000", PRIMEXM_OPENING_LABEL="typed by the owner")
        f = primexm_sync.run("manual", reader=FakeReader(), now=NOW, environ=other)
        self.assertEqual(f.closing, D("49802.75"))
        self.assertIn("typed by the owner", f.summary["opening_title"])

    def test_without_the_opening_setting_the_run_fails_and_says_which_setting(self):
        f = primexm_sync.run("daily", reader=FakeReader(), now=NOW, environ={})
        self.assertFalse(f.ok)
        self.assertIn("PRIMEXM_OPENING", f.error)
        self.assertEqual(PrimexmRow.objects.count(), 0)

    def test_the_flags_and_the_compensation_line_are_kept(self):
        wallet = WALLET + [w(12, ms(2026, 11, 12, 22, 1), "pl", 0, "-71.09", "PnL compensation", "n/a", 10)]
        f = run(reader=FakeReader(wallet=wallet, live=LIVE + D("124.63")))
        text = "\n".join(f.summary["flags"])
        self.assertIn("automatic DEPOSIT", text)
        self.assertEqual(D(f.summary["totals"]["compensation"]), D("124.63"))
        self.assertEqual(D(f.summary["totals"]["deposit"]), 0)


class Idempotent(TestCase):
    def test_a_second_run_adds_no_rows_and_changes_nothing(self):
        first = run()
        rows = list(PrimexmRow.objects.values_list("seq", "amount", "hidden_before"))
        days = list(PrimexmDay.objects.values_list("day", "opening", "closing", "pnl", "swap", "commission"))
        second = run(now=NOW.replace(hour=2))
        self.assertEqual((first.wallet_added, first.position_added), (5, 4))
        self.assertEqual((second.wallet_added, second.position_added), (0, 0))
        self.assertEqual(list(PrimexmRow.objects.values_list("seq", "amount", "hidden_before")), rows)
        self.assertEqual(list(PrimexmDay.objects.values_list("day", "opening", "closing", "pnl", "swap", "commission")), days)
        self.assertEqual((PrimexmRow.objects.count(), PrimexmPosition.objects.count(), PrimexmDay.objects.count()), (5, 4, 2))

    def test_a_daily_run_asks_only_from_two_days_before_the_newest_row(self):
        run()
        later = datetime(2026, 11, 20, 3, 0, tzinfo=timezone.utc)
        reader = FakeReader()
        f = run(reader=reader, now=later)
        self.assertEqual(f.window_from, datetime(2026, 11, 10, 22, 0, tzinfo=timezone.utc))

    def test_new_rows_are_added_once(self):
        run()
        more = WALLET + [w(12, ms(2026, 11, 12, 23, 0), "USD", 5, "48999.50", "commission: EURUSD|CASH_NOTIONAL|4002|", "4002", 5)]
        f = run(reader=FakeReader(wallet=more, live=LIVE - D("0.47")), now=NOW.replace(day=13, hour=3))
        self.assertEqual(f.wallet_added, 1)
        again = run(reader=FakeReader(wallet=more, live=LIVE - D("0.47")), now=NOW.replace(day=13, hour=4))
        self.assertEqual(again.wallet_added, 0)
        self.assertEqual(PrimexmRow.objects.count(), 6)

    def test_the_weekly_run_replaces_the_last_14_days(self):
        run()
        PrimexmRow.objects.filter(seq=3).update(comment="changed late")
        PrimexmRow.objects.create(account=ACC, seq=99, time=datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc), wallet="USD", type="API", balance=D("1"), amount=D("1"))
        f = run("weekly")
        self.assertTrue(f.ok, f.error)
        self.assertEqual(PrimexmRow.objects.get(seq=3).comment, "commission: XAUUSD|CASH_NOTIONAL|4001|")
        self.assertFalse(PrimexmRow.objects.filter(seq=99).exists())
        self.assertEqual(PrimexmRow.objects.count(), 5)                  # the made-up row is gone, the real ones are back


class Reconciliation(TestCase):
    def test_a_difference_with_no_hidden_row_to_explain_it_does_not_reconcile_and_is_shown(self):
        f = run(reader=FakeReader(live=LIVE + D("10.00"), positions=POSITIONS + [p(7, ms(2026, 11, 11, 22, 0), mode=2)]))     # seq 7 is a position row: no wallet row is hidden
        self.assertFalse(f.reconciles)
        self.assertEqual(f.ok, True)                                   # the fetch worked; the figures do not agree
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        self.assertContains(page, "DOES NOT RECONCILE")
        self.assertContains(page, "primexm-mismatch")

    def test_rows_hidden_at_the_end_are_taken_from_the_balance_PrimeXM_reports_and_said_so(self):
        # a pl row (seq 12, -3.00) is hidden by a later swap row (seq 13, no change): no row after it tells its amount, PrimeXM's balance does
        wallet = WALLET + [w(13, ms(2026, 11, 12, 22, 0), "swap", 1, "-1.5", "swap: GBPUSD|-0.00005", "n/a", 8)]
        reader = FakeReader(wallet=wallet, positions=POSITIONS + [p(7, ms(2026, 11, 11, 22, 0), mode=2), p(11, ms(2026, 11, 12, 22, 0), mode=2)], live=LIVE - D("3.00"))
        f = run(reader=reader)
        self.assertTrue(f.reconciles)
        self.assertEqual(f.closing, LIVE - D("3.00"))
        self.assertEqual(D(f.summary["unread_tail"]), D("-3"))
        self.assertIn("total of rows PrimeXM does not give one by one", "\n".join(f.summary["flags"]))

    def test_a_balance_that_is_only_cents_off_still_reconciles(self):
        self.assertTrue(run(reader=FakeReader(live=LIVE + D("0.04"))).reconciles is not False)


def owner_client(testcase):
    testcase.client.force_login(make_owner(get_user_model().objects.create_user("boss", password="b" * 12, is_staff=True)))


class Failures(TestCase):
    def test_a_failed_fetch_keeps_the_last_good_data_and_the_page_shows_the_error(self):
        run()
        rows = list(PrimexmRow.objects.values_list("seq", "amount"))
        days = list(PrimexmDay.objects.values_list("day", "closing"))
        bad = run(reader=FakeReader(fail=f"could not connect to the broker with {SECRET}"), now=NOW.replace(day=14, hour=3))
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
            run(reader=FakeReader(fail="the broker did not answer"))
        self.assertIn("the broker did not answer", logs.output[0])

    def test_a_run_that_stops_half_way_changes_nothing(self):
        run()
        before = list(PrimexmRow.objects.values_list("seq", "amount"))
        with mock.patch.object(primexm_sync, "rebuild", side_effect=RuntimeError("database trouble")):
            f = run("weekly", now=NOW.replace(day=14, hour=3))
        self.assertFalse(f.ok)
        self.assertEqual(list(PrimexmRow.objects.values_list("seq", "amount")), before)    # the weekly delete was rolled back

    def test_three_days_of_failures_in_a_row_make_it_stale(self):
        run()
        for day in (14, 15):
            run(reader=FakeReader(fail="down"), now=NOW.replace(day=day, hour=3))
        self.assertFalse(primexm_sync.stale(ACC))
        run(reader=FakeReader(fail="down"), now=NOW.replace(day=16, hour=3))
        self.assertTrue(primexm_sync.stale(ACC))
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        self.assertContains(page, "STALE")
        self.assertEqual(page.context["primexm"]["status"], "stale")

    def test_a_good_fetch_ends_the_stale_state(self):
        run()
        for day in (14, 15, 16):
            run(reader=FakeReader(fail="down"), now=NOW.replace(day=day, hour=3))
        self.assertTrue(primexm_sync.stale(ACC))
        run(now=NOW.replace(day=17, hour=3))
        self.assertFalse(primexm_sync.stale(ACC))

    def test_the_first_run_failing_leaves_no_zero_days(self):
        run(reader=FakeReader(fail="down"))
        self.assertEqual(PrimexmDay.objects.count(), 0)
        owner_client(self)
        page = self.client.get(reverse("lp_statement"))
        self.assertContains(page, "The last fetch failed")
        self.assertContains(page, "No PrimeXM data has been fetched yet")

    def test_the_command_exits_with_an_error_when_the_fetch_fails(self):
        with mock.patch.object(primexm_sync, "Reader", side_effect=primexm_sync.PrimexmError("reader missing")), self.assertRaises(SystemExit) as ctx:
            call_command("primexm_sync", "--kind", "daily", stdout=StringIO())
        self.assertEqual(ctx.exception.code, 1)


class PageReadsOnlyTheDatabase(TestCase):
    def test_the_page_never_calls_primexm(self):
        run()
        owner_client(self)

        def boom(*a, **k):
            raise AssertionError("the page called PrimeXM")

        with mock.patch.object(subprocess, "run", boom), mock.patch.object(subprocess, "Popen", boom), mock.patch.object(primexm_sync.Reader, "_run", boom), \
                mock.patch.object(primexm_sync, "run", boom), mock.patch.object(primexm_sync, "rebuild", boom):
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


class Secrets(TestCase):
    def test_scrub_removes_setting_values_but_keeps_the_statement_settings_readable(self):
        text = primexm_sync.scrub(f"login with {SECRET} failed, account ACC", ENV)
        self.assertNotIn(SECRET, text)
        self.assertIn("ACC", text)

    def test_nothing_in_the_database_holds_a_setting_value(self):
        run(reader=FakeReader(fail=f"broker refused {SECRET}"))
        run()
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
