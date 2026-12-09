"""Client agreement, risk disclosure and privacy policy: shown to clients, edited by the owner.

Until the owner saves their own text, the drafts in legal_drafts.py are shown. A page carries a draft warning while
it still has a part in [square brackets] for the company to fill in. A lawyer for the licence has to check the wording.
"""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render

from clients.models import log

from .decorators import role_required
from .legal_drafts import PRIVACY, RISK, TERMS
from .models import ROLE_OWNER, Setting

DOCS = {"terms": ("Client agreement", TERMS), "risk": ("Risk disclosure", RISK), "privacy": ("Privacy policy", PRIVACY)}


# the company facts typed in Settings fill the matching [bracket] in the drafts; a bracket stays until its fact is known
COMPANY_FACTS = (("[legal company name]", "legal_name"), ("[Legal company name]", "legal_name"), ("[registration number]", "legal_registration"),
                 ("[registered address]", "legal_address"), ("[regulator]", "legal_regulator"), ("[licence number]", "legal_licence"), ("[complaints email]", "support_email"))


def _draft(slug: str) -> str:
    text = DOCS[slug][1].replace("{company}", Setting.get("company_name")).replace("{retention}", Setting.get("kyc_retention_years"))
    for bracket, key in COMPANY_FACTS:
        if Setting.get(key).strip():
            text = text.replace(bracket, Setting.get(key).strip())
    return text.strip()


def page(request, slug):
    if slug not in DOCS:
        raise Http404()
    text = Setting.get(f"legal_{slug}").strip() or _draft(slug)
    return render(request, "core/legal.html", {"title": DOCS[slug][0], "text": text, "draft": "[" in text})


@role_required(ROLE_OWNER)
def edit(request):
    if request.method == "POST":
        for slug in DOCS:
            Setting.set(f"legal_{slug}", request.POST.get(slug, "").replace("\r\n", "\n").strip())
        log("legal_text_changed", actor=request.user, request=request, detail="agreement, risk and privacy text saved")
        messages.success(request, "Saved. Clients see the new text at once.")
        return redirect("legal_edit")
    docs = [(slug, title, Setting.get(f"legal_{slug}").strip() or _draft(slug)) for slug, (title, _) in DOCS.items()]
    return render(request, "core/legal_edit.html", {"docs": [(slug, title, value, value.count("[")) for slug, title, value in docs]})
