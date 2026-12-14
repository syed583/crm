"""python manage.py reconcile_mt5 --accounts accounts.csv --deals deals.xlsx [--crm crm.csv] [--out reconcile] [--demo]

Lists every difference between the CRM's trading accounts and the MT5 files. Read only. Without --crm the accounts come from the database."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from clients import reconcile


def _number(text):
    """A figure of the export as a number, so a negative one is not taken for a formula and written as text."""
    try:
        return float(text)
    except ValueError:
        return text


class Command(BaseCommand):
    help = "Compare the CRM's trading accounts with the MT5 accounts export and deals history (read only)."

    def add_arguments(self, parser):
        parser.add_argument("--accounts", required=True, type=Path, help="CSV from All MT5 accounts, Download for finance")
        parser.add_argument("--deals", required=True, type=Path, help="MT5 Manager Deals History spreadsheet (.xlsx)")
        parser.add_argument("--crm", type=Path, default=None, help="CSV of the CRM accounts; without it they are read from the database")
        parser.add_argument("--out", type=Path, default=Path("reconcile"), help="folder for the report (default: reconcile)")
        parser.add_argument("--demo", action="store_true", help="count demo accounts too")

    def handle(self, *args, **opts):
        try:
            accounts, account_dates = reconcile.read_accounts(opts["accounts"])
            deals, first, last = reconcile.read_deals(opts["deals"])
            crm = reconcile.read_crm_csv(opts["crm"]) if opts["crm"] else reconcile.crm_from_database()
        except (OSError, reconcile.ReconcileError) as exc:
            raise CommandError(str(exc))
        result = reconcile.compare(accounts, crm, deals, demo=opts["demo"])
        out = opts["out"]
        out.mkdir(parents=True, exist_ok=True)
        if opts["crm"]:
            crm_name = opts["crm"].name
        else:
            crm_name = "crm-accounts.csv"
            reconcile.write_csv(out / crm_name, reconcile.CRM_COLUMNS, ([r[c] for c in reconcile.CRM_COLUMNS] for r in crm))
        (out / "reconciliation.md").write_text(reconcile.report_text(
            result, accounts_name=opts["accounts"].name, deals_name=opts["deals"].name, crm_name=crm_name, deal_days=(first, last),
            account_dates=account_dates, demo=opts["demo"]), encoding="utf-8")
        keys = ("login", "name", "status", "client_id", "balance", "equity", "trades", "detail")
        reconcile.write_csv(out / "differences.csv",
                            ("Check", "Category", "Login", "Name", "Status", "CRM client ID", "Balance", "Equity", "Closed trades", "Detail"),
                            ([d["check"], reconcile.CHECKS[d["check"]], *[_number(d[k]) if k in ("balance", "equity") else d[k] for k in keys]]
                             for d in result["diffs"]))
        self.stdout.write("Logins: " + ", ".join(f"{k} {v}" for k, v in result["counts"].items()))
        for n, what in reconcile.CHECKS.items():
            self.stdout.write(f"{n}. {what}: {result['per_check'][n]}")
        self.stdout.write(f"Report: {out / 'reconciliation.md'}   Differences: {out / 'differences.csv'}")
