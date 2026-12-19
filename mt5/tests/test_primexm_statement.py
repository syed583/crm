from datetime import date
from decimal import Decimal as D

from django.test import SimpleTestCase

from mt5 import primexm_statement as ps

HEAD = "Account,Seq,Prev,Time,Wallet,Type,Currency,Balance,Amount,Comment,Comment 2,Position Seq\n"
EXPORT = HEAD + "\n".join([
    'A,1,-1,2026-11-11T11:20:00.157Z,USD,API,USD,1000,1000,"automatic DEPOSITautomatic DEPOSIT, acc: A, amount: 1000.00",,-1',
    'A,3,1,2026-11-11T11:23:29.943Z,USD,COMMISSION,USD,999.97,-0.03,commission: XAUUSD|CASH_NOTIONAL|4001|,4001,-1',
    'A,10,3,2026-11-11T11:27:34.319Z,USD,API,USD,48999.97,48000,"automatic DEPOSITautomatic DEPOSIT, acc: A, amount: 48000.00",,-1',
    'A,38,10,2026-11-11T22:00:00.000Z,pl,PL,USD,4.28,4.28,PnL adjustment: EURUSD|1.0,ConvRate 1.0,37',
    'A,40,38,2026-11-12T22:00:00.000Z,swap,SWAP,USD,-1.5,-1.5,swap: GBPUSD|-0.00005,n/a,39',
    'A,50,40,2026-11-13T02:58:58.256Z,pl,API,USD,129.28,124.63,PnL compensation,n/a,-1',
    'A,60,50,2026-11-13T22:00:00.000Z,pl,PL,USD,-70.72,-200,PnL adjustment: XAUUSD|1.0,ConvRate 1.0,59',
]) + "\n"
OPENING = D("49000")


def build(**kw):
    args = dict(rows=ps.parse_export(EXPORT), start=date(2026, 11, 1), end=date(2026, 11, 14), opening=OPENING, funded_through=date(2026, 11, 11))
    args.update(kw)
    return ps.build(**args)


class PrimexmStatementTests(SimpleTestCase):
    def test_rows_are_read_exactly(self):
        rows = ps.parse_export(EXPORT)
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[1]["amount"], D("-0.03"))
        self.assertEqual(rows[1]["ticket"], "4001")
        self.assertEqual(rows[1]["symbol"], "XAUUSD")
        self.assertEqual(rows[3]["symbol"], "EURUSD")

    def test_missing_column_is_an_error_not_a_zero(self):
        with self.assertRaisesMessage(ValueError, "Amount"):
            ps.parse_export("Account,Seq,Time,Wallet,Type,Currency,Balance,Comment\nA,1,2026-11-11T11:20:00Z,USD,API,USD,1,x\n")

    def test_funding_day_deposits_are_shown_but_not_counted(self):
        st = build()
        self.assertEqual(st["totals"]["deposit_in_opening"], D("49000"))
        self.assertEqual(st["totals"]["deposit"], D("0"))

    def test_a_later_deposit_is_counted_as_a_deposit(self):
        rows = EXPORT + 'A,70,60,2026-11-14T09:00:00.000Z,USD,API,USD,500,500,"automatic DEPOSITautomatic DEPOSIT, acc: A, amount: 500.00",,-1\n'
        st = ps.build(ps.parse_export(rows), date(2026, 11, 1), date(2026, 11, 14), OPENING, date(2026, 11, 11))
        self.assertEqual(st["totals"]["deposit"], D("500"))

    def test_compensation_is_its_own_line_never_a_deposit(self):
        st = build()
        self.assertEqual(st["totals"]["compensation"], D("124.63"))
        self.assertEqual(st["totals"]["deposit"], D("0"))

    def test_closing_is_opening_plus_every_counted_row(self):
        st = build()
        t = st["totals"]
        self.assertEqual(t["pnl"], D("-195.72"))
        self.assertEqual(t["commission"], D("-0.03"))
        self.assertEqual(t["swap"], D("-1.5"))
        self.assertEqual(st["closing"], OPENING + D("-195.72") + D("-0.03") + D("-1.5") + D("124.63"))

    def test_days_before_the_first_row_are_not_in_history(self):
        st = build()
        self.assertEqual(st["gap"]["text"], ps.NOT_IN_HISTORY)
        self.assertEqual((st["gap"]["from"], st["gap"]["to"]), (date(2026, 11, 1), date(2026, 11, 10)))
        self.assertEqual(st["days"][0]["date"], date(2026, 11, 11))
        self.assertEqual(st["days"][0]["opening"], OPENING)

    def test_daily_rows_chain_opening_to_closing(self):
        st = build()
        for a, b in zip(st["days"], st["days"][1:]):
            self.assertEqual(a["closing"], b["opening"])

    def test_portal_difference_is_shown_and_over_005_is_not_ok(self):
        st = build(portal_closing=D("43237.41"))
        self.assertFalse(st["checks"]["ok"])
        close = ps.cents(st["closing"])
        st = build(portal_closing=close + D("0.01"))
        self.assertTrue(st["checks"]["ok"])
        self.assertEqual(st["checks"]["vs_portal_rounded"], D("-0.01"))

    def test_flags_name_the_label_the_gap_the_entered_opening_and_the_unverified_figure(self):
        st = build(expected_closing=D("1"), unverified_opening=D("40000"))
        text = "\n".join(ps.flags(st))
        for part in ("automatic DEPOSIT", ps.NOT_IN_HISTORY, "entered by the user", "included in the opening", "user-stated, not verified", "rounding"):
            self.assertIn(part, text)
        self.assertEqual(st["opening"], OPENING)            # the unverified figure is never used

    def test_detail_rows_keep_the_ticket_and_the_kind(self):
        rows = ps.detail_rows(build())
        commission = [r for r in rows if r["commission"]]
        self.assertEqual(commission[0]["ticket"], "4001")
        self.assertEqual(commission[0]["symbol"], "XAUUSD")
        self.assertEqual(rows[0]["type"], "included in opening")
        self.assertEqual({r["type"] for r in rows}, {"included in opening", "commission", "trade profit/loss", "swap", "PnL compensation"})
