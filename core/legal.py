"""Client agreement, risk disclosure and privacy policy: shown to clients, edited by the owner.

Until the owner saves their own text, a clearly marked outline is shown. It is not legal advice and not a
usable agreement; a lawyer for the licence has to supply the real wording.
"""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render

from clients.models import log

from .decorators import role_required
from .models import ROLE_OWNER, Setting

DOCS = {
    "terms": ("Client agreement", """1. Who we are
[Company name, registration number, licence and regulator, registered address]

2. Services
[What is offered, on which platform, to which countries, and who may not open an account]

3. Accounts, deposits and withdrawals
[How accounts are opened, accepted payment methods, processing times, fees]

4. Orders and execution
[How orders are executed, the role of the company as counterparty or agent, conflicts of interest]

5. Bonuses and promotions
[Conditions, trading requirements and removal of credit]

6. Closing an account, complaints and governing law
[Notice periods, complaint handling, courts or arbitration]
"""),
    "risk": ("Risk disclosure", """Trading foreign exchange and contracts for difference carries a high level of risk and may not be suitable for you.

[State the leverage offered and what it means for losses]
[State that you can lose all money deposited, and whether losses can exceed deposits]
[State the percentage of retail accounts that lose money, if your regulator requires it]
[State that past results, including copy trading and PAMM results, do not predict future results]
"""),
    "privacy": ("Privacy policy", """1. What we collect
Name, contact details, date of birth, identity documents and photo, bank or wallet details, trading and payment records.

2. Why we collect it
[Account opening, identity checks required by law, payments, support, marketing with your consent]

3. Who sees it
[Staff with a need, payment and platform providers, regulators; list any transfer outside the country]

4. How long we keep it
[Retention period required by your licence]

5. Your rights and contact
[Access, correction, deletion, withdrawing consent, and the address to write to]
"""),
}


def page(request, slug):
    if slug not in DOCS:
        raise Http404()
    title, outline = DOCS[slug]
    saved = Setting.get(f"legal_{slug}").strip()
    return render(request, "core/legal.html", {"title": title, "text": saved or outline, "draft": not saved})


@role_required(ROLE_OWNER)
def edit(request):
    if request.method == "POST":
        for slug in DOCS:
            Setting.set(f"legal_{slug}", request.POST.get(slug, "").strip())
        log("legal_text_changed", actor=request.user, request=request, detail="agreement, risk and privacy text saved")
        messages.success(request, "Saved. Clients see the new text at once.")
        return redirect("legal_edit")
    docs = [(slug, title, Setting.get(f"legal_{slug}"), outline) for slug, (title, outline) in DOCS.items()]
    return render(request, "core/legal_edit.html", {"docs": docs})
