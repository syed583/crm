"""Owner-only button on the payment gateways page: ask RameePay for the wallet balance (a read-only call) to learn whether this server
can reach RameePay and whether the agent code and key are accepted. No money moves, nothing is changed, and the balance is not shown."""

from django.contrib import messages
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from clients import rameepay

from .decorators import role_required
from .models import ROLE_OWNER

HINTS = (
    ("not set up", "Put RAMEEPAY_AGENT_CODE, RAMEEPAY_ENCRYPTION_KEY and RAMEEPAY_SIGNING_KEY (each key is 64 characters, from the seller portal's APIs page) in C:\\crm\\.env and restart STG-CRM."),
    ("could not be reached", "This server cannot reach RameePay. Check the server's internet and firewall (outgoing must be allowed), and ask RameePay "
                             "whether they only accept calls from an allowed server address; if so, give them this server's public address."),
    ("did not accept the agent code", "Copy the agent code, the Encryption Key and the Signing Key again from the RameePay seller portal (APIs page) into .env. Regenerating keys there replaces both."),
    ("Check the Encryption Key", "RameePay answered, but the Encryption Key does not open its answer. Copy it again from the RameePay seller portal into .env."),
    ("clock is out of sync", "Set this server's date and time to automatic (internet time), then press the button again."),
    ("IP not allowed", "Please ask RameePay support to allow this server's public address."),
    ("not answering", "Calls to RameePay are paused for a minute after several failures in a row. Wait a minute and press the button again."),
)


@role_required(ROLE_OWNER)
@require_POST
def check_rameepay(request):
    try:
        rameepay.balance()
    except rameepay.RameePayError as exc:
        hint = next((h for needle, h in HINTS if needle in str(exc)), "Those are the words RameePay gave; if they are not clear, ask RameePay support.")
        messages.error(request, f"RameePay did not accept the test: {exc} {hint}")
    else:
        messages.success(request, "RameePay answered: this server reaches it and the agent code and key are accepted. No money moved. "
                                  "If a deposit still fails, the reason is written on the rejected request (Deposits and withdrawals, Rejected).")
    return redirect("gateways")
