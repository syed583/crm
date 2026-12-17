"""Applications: declarations, company applications, applications staff make for a client, and the automatic account.

A client (or staff for them) fills the details; identity is approved only when nothing required is missing, and an
application a staff member created is approved by somebody else.
"""

from __future__ import annotations

import secrets

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.access import allowed, is_blocked
from core.countries import COUNTRY_CHOICES
from core.decorators import role_required
from core.models import ROLE_COMPLIANCE, ROLE_OWNER, ROLE_SALES, Setting
from core.parsing import safe_int
from core.uploads import check_upload
from mt5.manager_service import ManagerServiceError
from mt5.models import MAX_LEVERAGE, LeverageOption

from .decorators import client_required
from .models import Client, CompanyPerson, CompanyProfile, Declaration, KYCDocument, TradingAccount, log, openable_mappings
from .services import AccountRuleError, open_account

COMPANY_DOCUMENTS = ("certificate_of_incorporation", "memorandum", "shareholder_register", "board_resolution", "company_address")


def missing(client: Client) -> list[str]:
    """What still has to be given before this application can be approved."""
    out = []
    if not Declaration.objects.filter(client=client).exists():
        out.append("the declarations")
    if client.entity_type == Client.Entity.COMPANY:
        if not CompanyProfile.objects.filter(client=client).exists():
            out.append("the company details")
        roles = set(client.company_people.values_list("role", flat=True))
        if CompanyPerson.Role.OWNER not in roles:
            out.append("at least one beneficial owner")
        if CompanyPerson.Role.SIGNATORY not in roles:
            out.append("at least one authorised signatory")
        if not client.documents.filter(doc_type="certificate_of_incorporation").exists():
            out.append("the certificate of incorporation")
    return out


def auto_open_account(client: Client, *, actor, request=None) -> TradingAccount | None:
    """After identity is approved, open the live account the owner chose for this (off unless chosen)."""
    mapping = openable_mappings("live").filter(pk=safe_int(Setting.get("auto_account_mapping"), 0)).first()
    leverage = LeverageOption.objects.filter(pk=safe_int(Setting.get("auto_account_leverage"), 0), active=True, value__lte=MAX_LEVERAGE).first()
    if mapping is None or leverage is None or client.accounts.filter(kind="live").exists():
        return None
    try:
        account, _ = open_account(client, mapping, leverage, "live", actor=actor, request=request)
    except (AccountRuleError, ManagerServiceError) as exc:
        log("auto_account_failed", actor=actor, client=client, request=request, detail=str(exc)[:250])
        return None
    log("auto_account_opened", actor=actor, client=client, account=account, request=request)
    return account


OCCUPATIONS = ["Employed (job)", "Self-employed", "Business owner", "Retired", "Student", "Homemaker", "Unemployed", "Other"]
TAX_NUMBER_NA = "N/A"                                                                        # what is kept when the client has no tax number


class DeclarationForm(forms.ModelForm):
    """Declarations: occupation and tax country are picked from lists, the tax number is first answered applicable / not applicable, and the
    politically exposed question is Yes / No. The values are kept as before (text and True / False), so nothing in the database changes."""
    occupation = forms.ChoiceField(label="Occupation (or the company's business)", choices=[("", "Select")] + [(o, o) for o in OCCUPATIONS])
    tax_country = forms.ChoiceField(label="Country where you pay tax", choices=[("", "Select")] + list(COUNTRY_CHOICES))
    tax_number_status = forms.ChoiceField(label="Tax number", required=False, choices=[("applicable", "Applicable (I have one)"), ("na", "Not applicable")])
    pep = forms.TypedChoiceField(label="Are you a politically exposed person (or closely linked to one)?", required=False, coerce=lambda v: v == "yes",
                                 empty_value=False, choices=[("no", "No"), ("yes", "Yes")], initial="no")
    confirm = forms.BooleanField(label="I confirm that these answers are true and I will tell you if they change.")

    class Meta:
        model = Declaration
        fields = ["occupation", "source_of_funds", "annual_income", "experience", "tax_country", "tax_number", "pep", "us_person"]
        labels = {"tax_number": "Tax number (if applicable)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        d = self.instance if self.instance.pk else None
        if d is not None:
            if d.occupation and d.occupation not in OCCUPATIONS:                           # an older free-text answer stays selectable
                self.fields["occupation"].choices = list(self.fields["occupation"].choices) + [(d.occupation, d.occupation)]
            self.initial["pep"] = "yes" if d.pep else "no"
            self.initial["tax_number_status"] = "applicable" if d.tax_number and d.tax_number != TAX_NUMBER_NA else "na"
        else:
            self.initial.setdefault("tax_number_status", "applicable")
        self.fields["tax_number"].required = False
        self.order_fields(["occupation", "source_of_funds", "annual_income", "experience", "tax_country", "tax_number_status", "tax_number", "pep", "us_person", "confirm"])

    def clean(self):
        data = super().clean()
        number = (data.get("tax_number") or "").strip()
        status = data.get("tax_number_status") or ("applicable" if number else "na")          # a form without the choice: a number means applicable
        if status == "na":
            data["tax_number"] = TAX_NUMBER_NA
        elif not number or number == TAX_NUMBER_NA:
            self.add_error("tax_number", "Enter your tax number, or choose Not applicable.")
        return data


class CompanyForm(forms.ModelForm):
    country_of_incorporation = forms.ChoiceField(choices=COUNTRY_CHOICES)

    class Meta:
        model = CompanyProfile
        fields = ["company_name", "registration_number", "country_of_incorporation", "address", "business", "website"]

    def clean_country_of_incorporation(self):
        country = self.cleaned_data["country_of_incorporation"]
        if is_blocked(country):
            raise forms.ValidationError(f"We cannot serve companies registered in {country}.")
        return country


class PersonForm(forms.ModelForm):
    class Meta:
        model = CompanyPerson
        fields = ["role", "full_name", "date_of_birth", "nationality", "ownership_pct", "id_document"]
        widgets = {"date_of_birth": forms.DateInput(attrs={"type": "date"})}

    def clean_ownership_pct(self):
        pct = self.cleaned_data.get("ownership_pct")
        if pct is not None and not 0 <= pct <= 100:
            raise forms.ValidationError("Between 0 and 100.")
        return pct

    def clean_id_document(self):
        f = self.cleaned_data.get("id_document")
        return check_upload(f) if f else f


def _handle(request, client: Client, *, actor) -> bool:
    """One posted section of an application. True when something was saved."""
    action = request.POST.get("section")
    if action in ("company", "person") and client.kyc_status == Client.KYC.APPROVED and actor.pk == client.user_id:
        raise AccountRuleError("The application is already approved; ask compliance to change it.")
    if action == "type":
        if client.kyc_status == Client.KYC.APPROVED:
            raise AccountRuleError("The application is already approved.")
        client.entity_type = Client.Entity.COMPANY if request.POST.get("entity_type") == "company" else Client.Entity.INDIVIDUAL
        client.save(update_fields=["entity_type"])
    elif action == "declaration":
        form = DeclarationForm(request.POST, instance=Declaration.objects.filter(client=client).first())
        if not form.is_valid():
            raise AccountRuleError("Declarations: " + form.errors.as_text().replace("*", ""))
        d = form.save(commit=False)
        d.client, d.declared_at = client, timezone.now()
        d.save()
    elif action == "company":
        form = CompanyForm(request.POST, instance=CompanyProfile.objects.filter(client=client).first())
        if not form.is_valid():
            raise AccountRuleError("Company: " + form.errors.as_text().replace("*", ""))
        company = form.save(commit=False)
        company.client = client
        company.save()
    elif action == "person":
        form = PersonForm(request.POST, request.FILES)
        if not form.is_valid():
            raise AccountRuleError("Person: " + form.errors.as_text().replace("*", ""))
        person = form.save(commit=False)
        person.client = client
        person.save()
    elif action == "remove_person":
        if client.kyc_status == Client.KYC.APPROVED:
            raise AccountRuleError("The application is already approved; ask compliance to change it.")
        client.company_people.filter(pk=safe_int(request.POST.get("person"), 0)).delete()
    elif action == "document":
        doc_type = request.POST.get("doc_type")
        upload = request.FILES.get("file")
        if doc_type not in KYCDocument.Type.values or upload is None:
            raise AccountRuleError("Choose the kind of document and a file.")
        try:
            upload = check_upload(upload)
        except forms.ValidationError as exc:
            raise AccountRuleError(" ".join(exc.messages))
        KYCDocument.objects.create(client=client, doc_type=doc_type, file=upload, original_name=upload.name[:255])
    else:
        return False
    log("application_updated", actor=actor, client=client, request=request, detail=action)
    try:
        from . import kyc_sumsub
        kyc_sumsub.finish_if_green(client, request=request)       # Sumsub said GREEN earlier and only these details were missing
    except Exception as exc:                                       # noqa: BLE001 - saving the application must never fail because of it
        log("sumsub_error", client=client, request=request, detail=f"finish after declarations: {type(exc).__name__}: {str(exc)[:160]}")
    return True


def _context(client: Client) -> dict:
    return {"client": client, "missing": missing(client), "declaration_form": DeclarationForm(instance=Declaration.objects.filter(client=client).first()),
            "declaration": Declaration.objects.filter(client=client).first(),
            "company_form": CompanyForm(instance=CompanyProfile.objects.filter(client=client).first()), "person_form": PersonForm(),
            "people": client.company_people.all(), "documents": client.documents.all(),
            "document_types": [c for c in KYCDocument.Type.choices if client.entity_type == "company" or c[0] not in COMPANY_DOCUMENTS]}


@client_required
def my_application(request):
    client = request.client
    if request.method == "POST":
        try:
            if _handle(request, client, actor=request.user):
                messages.success(request, "Saved.")
                from .kyc import submit_if_complete
                if submit_if_complete(client, request=request):
                    messages.success(request, "Everything is in. We are reviewing your documents and will get back to you soon.")
                    return redirect("client_kyc")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return redirect("client_application")
    return render(request, "clients/application.html", {**_context(client), "staff_view": False})


@role_required(ROLE_OWNER, ROLE_COMPLIANCE, ROLE_SALES)
def client_application_staff(request, pk):
    client = get_object_or_404(Client.objects.select_related("user"), pk=pk)
    if request.method == "POST":
        try:
            if request.POST.get("section") == "submit":
                if not client.documents.exists():
                    raise AccountRuleError("Add at least one document first.")
                client.kyc_status, client.kyc_submitted_at, client.kyc_reject_reason = Client.KYC.PENDING, timezone.now(), ""
                client.save(update_fields=["kyc_status", "kyc_submitted_at", "kyc_reject_reason"])
                log("kyc_submitted", actor=request.user, client=client, request=request, detail="sent for review by staff")
                messages.success(request, "Sent for review.")
            elif _handle(request, client, actor=request.user):
                messages.success(request, "Saved.")
        except AccountRuleError as exc:
            messages.error(request, str(exc))
        return redirect("staff_client_application", pk=pk)
    return render(request, "clients/application.html", {**_context(client), "staff_view": True, "may_view_documents": allowed(request.user, "documents")})


class NewClientForm(forms.Form):
    entity_type = forms.ChoiceField(choices=[("individual", "A person"), ("company", "A company")], label="Application for")
    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()
    phone = forms.CharField(max_length=40)
    country = forms.ChoiceField(choices=[("", "Select")] + list(COUNTRY_CHOICES), label="Country of residence")
    date_of_birth = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    partner = forms.ModelChoiceField(queryset=None, required=False, label="Partner (IB), optional",
                                     help_text="The client goes under this IB now; their live accounts open in the IB's group.")

    def __init__(self, *args, with_partner: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        if with_partner:
            from ib.models import IBProfile
            self.fields["partner"].queryset = IBProfile.objects.filter(status="active").select_related("client__user").order_by("code")
            self.fields["partner"].label_from_instance = lambda ib: f"{ib.code} - {ib.client}"
        else:
            del self.fields["partner"]

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        users = get_user_model().objects
        if users.filter(email__iexact=email).exists() or users.filter(username__iexact=email).exists():
            raise forms.ValidationError("Someone with this email already exists.")
        return email

    def clean_country(self):
        country = self.cleaned_data["country"]
        if is_blocked(country):
            raise forms.ValidationError(f"We cannot open accounts for residents of {country}.")
        return country


@role_required(ROLE_OWNER, ROLE_COMPLIANCE, ROLE_SALES)
def new_client(request):
    """Staff start an application for someone. The person sets their own password from Forgot password."""
    from core.models import MONEY_ROLES, has_role
    form = NewClientForm(request.POST or None, with_partner=has_role(request.user, *MONEY_ROLES))   # who may move clients between IBs
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        with transaction.atomic():
            user = get_user_model().objects.create_user(username=d["email"], email=d["email"], password=secrets.token_urlsafe(32),
                                                        first_name=d["first_name"], last_name=d["last_name"])
            client = Client.objects.create(user=user, phone=d["phone"], country=d["country"], date_of_birth=d["date_of_birth"],
                                           entity_type=d["entity_type"], owner=request.user, onboarded_by=request.user)
            log("client_onboarded_by_staff", actor=request.user, client=client, request=request, detail=d["entity_type"])
            if d.get("partner"):                 # created and placed under the IB in the same step
                from ib.services import assign_client
                assign_client(client, d["partner"], actor=request.user, source="staff", request=request)
        messages.success(request, "Client created" + (f" under partner {d['partner'].code}" if d.get("partner") else "")
                         + ". Add the documents and details, then send for review. The client sets a password with Forgot password.")
        return redirect("staff_client_application", pk=client.pk)
    return render(request, "staff/new_client.html", {"form": form})
