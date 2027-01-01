"""Read-only RameePay V2 check: asks for the wallet balance and says, in plain words, what RameePay answered.

It sends nothing that changes money and prints no key, no agent code and no balance. Use it when "Test the connection" fails, to see
RameePay's own reason (wrong keys, server address not allowed, wrong clock, ...).
"""

from django.core.management.base import BaseCommand

from clients import rameepay


class Command(BaseCommand):
    help = "Read-only: ask RameePay (V2) for the balance and say whether it accepted this server. Prints no secrets and no amounts."

    def handle(self, *args, **options):
        agent, enc, sig = rameepay._env()
        self.stdout.write("In .env: agent code {}, Encryption Key {}, Signing Key {}.".format(
            *("yes" if ok else "NO" for ok in (bool(rameepay.AGENT.match(agent)), bool(rameepay.HEX64.match(enc)), bool(rameepay.HEX64.match(sig))))))
        if not rameepay.configured():
            self.stdout.write("NOT SET UP: each key must be exactly 64 letters/digits (0-9, a-f) as shown once in the RameePay seller portal (APIs page).")
            return
        try:
            result = rameepay.balance()
        except rameepay.RameePayError as exc:
            self.stdout.write(f"REFUSED (RameePay code {exc.code if exc.code is not None else 'none'}): {exc}")
            return
        self.stdout.write("WORKS: RameePay accepted the agent code, both keys, the signature and this server's address, and its answer was read. "
                          "(Sandbox answer)" if result.get("demo") else "WORKS: RameePay accepted the agent code, both keys, the signature and this server's address, and its answer was read.")
