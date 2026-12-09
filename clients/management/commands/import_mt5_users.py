"""Import the people who already trade on the MT5 server as CRM clients (matched by email), then invite them.

Without --apply it only shows what would happen. It never writes to the MT5 server.
    python manage.py import_mt5_users                        # preview
    python manage.py import_mt5_users --apply                # create clients and link accounts (no email)
    python manage.py import_mt5_users --invite 50 --base-url https://crm.example.com
"""

from django.core.management.base import BaseCommand, CommandError

from clients import mt5_import as imp
from clients.services import AccountRuleError


class Command(BaseCommand):
    help = "Import existing MT5 users as CRM clients. Preview unless --apply is given."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="really create the clients and link the accounts")
        parser.add_argument("--invite", type=int, default=0, help="send this many invitation emails (at most %d)" % imp.INVITE_BATCH)
        parser.add_argument("--save-read", default="", help="read the MT5 server (read only) and save what it holds to this file, then stop")
        parser.add_argument("--from-read", default="", help="use a saved read instead of connecting to the MT5 server")
        parser.add_argument("--skipped-csv", default="", help="write the left-out accounts and the reason for each to this file")
        parser.add_argument("--exclude-logins", default="", help="comma-separated MT5 logins to leave out on purpose")
        parser.add_argument("--base-url", default="", help="the CRM address used in the email link, e.g. https://crm.example.com")

    def handle(self, *args, **opts):
        if opts["save_read"]:
            read = imp.read_server()
            imp.save_read(read, opts["save_read"])
            self.stdout.write(f"Saved a read of {len(read.users)} MT5 accounts to {opts['save_read']}. Nothing was changed on the server.")
            return
        read = imp.load_read(opts["from_read"]) if opts["from_read"] else imp.read_server()
        exclude = {int(x) for x in opts["exclude_logins"].split(",") if x.strip().isdigit()}
        plan = imp.build_plan(read, exclude=exclude)
        self.stdout.write(f"MT5 accounts: {plan.total}; new clients: {plan.to_create}; existing clients matched: {plan.to_attach}; accounts to link: {plan.accounts}")
        for reason, n in plan.skipped_rows:
            self.stdout.write(f"  left out: {reason}: {n}")
        if opts["apply"]:
            r = imp.apply_plan(None, read=read, exclude=exclude)
            self.stdout.write(self.style.SUCCESS(f"created {r['created']}, matched {r['matched']}, linked {r['attached']}"))
            for line in r["errors"]:
                self.stdout.write(self.style.WARNING(line))
        if opts["skipped_csv"]:
            import csv
            with open(opts["skipped_csv"], "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["login", "group", "reason"])
                for login, group, reason in plan.skipped_accounts:
                    w.writerow([login, group, reason])
        if not opts["apply"] and not opts["invite"]:
            self.stdout.write("Preview only. Add --apply to do it.")
        if opts["invite"]:
            if not opts["base_url"].startswith(("http://", "https://")):
                raise CommandError("Give --base-url, for example https://crm.example.com")
            try:
                r = imp.send_invitations(None, opts["base_url"], limit=opts["invite"])
            except AccountRuleError as exc:
                raise CommandError(str(exc))
            self.stdout.write(f"invitations sent {r['sent']}, failed {r['failed']}, still waiting {r['left']}")
