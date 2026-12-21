"""Check the TRD Astro connection from this computer. Read only: it asks for the Terms version, creates nothing.

    python manage.py astro_check

It says whether a key is set (never the key itself), whether it is a test or a live key, and whether TRD Astro answers. When TRD Astro only accepts calls from listed server
addresses and this one is not listed, it prints the address TRD Astro saw, so it can be added to "Allowed IP addresses" on their admin page.
"""

from django.core.management.base import BaseCommand

from clients import astro


class Command(BaseCommand):
    help = "Check the TRD Astro connection (read only)."

    def handle(self, *args, **options):
        if not astro.configured():
            self.stdout.write("TRD_ASTRO_KEY is not set in .env: Astro is switched off and the box is hidden on the client home page.")
            return
        self.stdout.write(f"Key kind: {astro.mode()} ({'demo data, nothing stored at TRD Astro' if astro.mode() == 'test' else 'real clients'}). Address: {astro.base_url()}")
        try:
            t = astro.terms()
        except astro.AstroError as err:
            self.stdout.write(f"TRD Astro did not accept the call: {err.status or 'no answer'} {err.code}: {err.message}")
            ip = err.data.get("your_ip")
            if err.code == "ip_not_allowed" and ip:
                self.stdout.write(f"This server's address as TRD Astro sees it: {ip}. Add it under 'Allowed IP addresses' on the TRD Astro admin page, then run this again.")
            return
        self.stdout.write(f"OK. Terms version in force: {t.get('version')}.")
