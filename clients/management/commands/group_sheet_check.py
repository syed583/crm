from datetime import date

from django.core.management.base import BaseCommand, CommandError

from clients import group_sheet_check as check


class Command(BaseCommand):
    help = ("Read only. Checks a manual Excel group sheet (for example VR 19.xlsx) against the CRM's formulas, and with --crm against MT5's profit and loss and "
            "deposits for the same dates. Prints logins only. Changes nothing.")

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--pct", required=True, help="our sharing %% used in the sheet, for example 50")
        parser.add_argument("--from", dest="start", help="first day, YYYY-MM-DD (needed with --crm)")
        parser.add_argument("--to", dest="end", help="last day, YYYY-MM-DD (needed with --crm)")
        parser.add_argument("--crm", action="store_true", help="also compare the sheet's P&L and deposit with what MT5 gives for those dates")

    def handle(self, *args, **opts):
        from clients import group_sheet
        pct = group_sheet.parse_pct(opts["pct"])
        if pct is None:
            raise CommandError("--pct must be a number from 0 to 100.")
        rows = check.read_rows(opts["file"])
        a = check.analyse(rows, pct)
        w = self.stdout.write
        w(f"{a['rows']} accounts, our sharing {pct} %")
        w("")
        w("Totals            profit and loss | deposit | company P&L | company deposit")
        for label, t in (("As in the sheet", a["sheet_totals"]), ("CRM formulas", a["crm_totals"])):
            w(f"{label:<17} {t['pl']:>12} | {t['deposit']:>10} | {t['co_pl']:>10} | {t['co_dep']:>10}")
        w(f"Difference (CRM - sheet): company P&L {a['crm_totals']['co_pl'] - a['sheet_totals']['co_pl']}, company deposit {a['crm_totals']['co_dep'] - a['sheet_totals']['co_dep']}")
        w("")
        w(f"Cells that are text, counted as 0: {len(a['text'])}")
        for t in a["text"]:
            w(f"  row {t['row']} login {t['login']} {t['column']}: text {t['text']!r}")
        w(f"Cells that point at another row: {len(a['other_row'])}")
        for t in a["other_row"]:
            w(f"  row {t['row']} login {t['login']} {t['column']}: {t['formula']}")
        w(f"Cells with a typed number where a formula belongs: {len(a['hardcoded'])} ({sum(1 for h in a['hardcoded'] if h['value'] != h['crm'])} with a wrong value)")
        w(f"Cells whose value is not what the CRM formula gives: {len(a['wrong'])}")
        for t in a["wrong"]:
            w(f"  row {t['row']} login {t['login']} {t['column']}: sheet {t['sheet']}, CRM {t['crm']}, difference {t['difference']}  [{t['formula']}]")
        if opts["crm"]:
            if not (opts["start"] and opts["end"]):
                raise CommandError("--crm needs --from and --to.")
            m = check.compare_with_mt5(rows, date.fromisoformat(opts["start"]), date.fromisoformat(opts["end"]))
            w("")
            w("Against MT5 (through the CRM):")
            for g, text in m["groups"].items():
                w(f"  {g}: {text}")
            w(f"Profit and loss or deposit not the same as in the CRM: {len(m['different'])}")
            for t in m["different"]:
                w(f"  row {t['row']} login {t['login']} {t['column']}: sheet {t['sheet']}, CRM {t['crm']}, difference {t['difference']}")
            w(f"In the sheet but not in its group in the CRM: {m['only_in_sheet']}")
            w(f"In the CRM group with activity but not in the sheet: {m['only_in_crm']}")
