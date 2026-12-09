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
        parser.add_argument("--base-url", default="", help="the CRM address used in the email link, e.g. https://crm.example.com")

    def handle(self, *args, **opts):
        plan = imp.build_plan()
        self.stdout.write(f"MT5 accounts: {plan.total}; new clients: {plan.to_create}; existing clients matched: {plan.to_attach}; accounts to link: {plan.accounts}")
        for reason, n in plan.skipped_rows:
            self.stdout.write(f"  left out: {reason}: {n}")
        if opts["apply"]:
            r = imp.apply_plan(None)
            self.stdout.write(self.style.SUCCESS(f"created {r['created']}, matched {r['matched']}, linked {r['attached']}"))
            for line in r["errors"]:
                self.stdout.write(self.style.WARNING(line))
        elif not opts["invite"]:
            self.stdout.write("Preview only. Add --apply to do it.")
        if opts["invite"]:
            if not opts["base_url"].startswith(("http://", "https://")):
                raise CommandError("Give --base-url, for example https://crm.example.com")
            try:
                r = imp.send_invitations(None, opts["base_url"], limit=opts["invite"])
            except AccountRuleError as exc:
                raise CommandError(str(exc))
            self.stdout.write(f"invitations sent {r['sent']}, failed {r['failed']}, still waiting {r['left']}")
