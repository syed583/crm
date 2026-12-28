"""The client's own pages: register, home, KYC upload, open account, credentials, password reset."""

import logging
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.lockout import too_many_signups
from core.uploads import check_upload
from mt5.manager_service import ManagerServiceError, using_fake_backend

from .symbols import symbols_of
from .decorators import client_required
from .forms import KYCUploadForm, OpenAccountForm, RegisterForm
from .models import Client, KYCDocument, TradingAccount, log
from . import kyc as verification
from .ocr import scan_document
from .onboarding import missing as application_missing
from .services import AccountRuleError, open_account, refresh_account, reset_password, submit_kyc

ONE_TIME_KEY = "one_time_credentials"
from core.crypto import from_session, sealed_for_session  # noqa: E402
MOST_ACCOUNTS = {"live": 10, "demo": 1}     # a client opening by themselves (one demo account each); staff can open more
UPLOADS_PER_DAY = 40


@login_required
def post_login(request):
    """Send staff to the dashboard and clients to their home page."""
    if request.user.is_staff:
        return redirect("dashboard")
    return redirect("client_home")


def register(request):
    if request.user.is_authenticated:
        return redirect("post_login")
    # The partner comes from the link (/r/CODE/ or ?ref=CODE): remembered for this visitor, so it still counts if they browse away and
    # come back to sign up. There is no code box on the page: nothing to type.
    from ib.models import IBProfile
    typed = (request.GET.get("ref") or request.POST.get("ref") or request.POST.get("referral_code") or "").strip().upper()[:16]
    ref = typed or (request.session.get("ref") or "")
    partner = IBProfile.objects.filter(code=ref, status=IBProfile.Status.ACTIVE).select_related("client__user").first() if ref else None
    ref_invalid = bool(ref and partner is None)             # a link to a partner who is not active (yet), or a wrong code
    if partner and request.method == "GET" and request.session.get("ref") != partner.code:
        request.session["ref"] = partner.code
    # The IB link (/i/CODE/ or ?ibref=CODE): the person signs up as a sub-IB of that partner and waits for the partner's decision.
    ib_typed = (request.GET.get("ibref") or request.POST.get("ibref") or "").strip().upper()[:16]
    ib_code = ib_typed or (request.session.get("ibref") or "")
    ib_parent = IBProfile.objects.filter(code=ib_code, status=IBProfile.Status.ACTIVE, can_invite=True).select_related("client__user").first() if ib_code else None
    if ib_parent and request.method == "GET" and request.session.get("ibref") != ib_parent.code:
        request.session["ibref"] = ib_parent.code
    if ib_parent:
        partner, ref, ref_invalid = None, "", False                 # an IB link and a client link do not mix: this person is joining as an IB
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and too_many_signups(request):
        messages.error(request, "Too many tries from your connection. Please wait 15 minutes.")
        return redirect("register")
    if request.method == "POST" and form.is_valid():
        user = form.save()
        user.client.terms_accepted_at = timezone.now()
        user.client.save(update_fields=["terms_accepted_at"])
        log("client_registered", actor=user, client=user.client, request=request, detail="terms accepted at signup")
        if partner:
            try:
                from ib.services import attribute_referral
                if attribute_referral(user.client, partner.code) is None and not user.client.referred_by_id:
                    logging.getLogger("crm.referral").warning("Referral %s was not attached to client %s", partner.code, user.client.pk)
            except Exception as exc:                        # signing up must never fail because of the partner link
                logging.getLogger("crm.referral").warning("Referral %s could not be attached to client %s (%s: %s)", partner.code, user.client.pk,
                                                         type(exc).__name__, str(exc)[:200])
        request.session.pop("ref", None)
        if ib_parent:
            try:
                from ib.services import apply_under
                apply_under(user.client, ib_parent, request=request)
                request.session["joined_ib_under"] = ib_parent.code
            except Exception as exc:                        # signing up must never fail because of the IB link
                logging.getLogger("crm.referral").warning("IB link %s could not be used for client %s (%s: %s)", ib_parent.code, user.client.pk, type(exc).__name__, str(exc)[:200])
            request.session.pop("ibref", None)
        try:  # the client also appears in the sales pipeline
            from sales.services import create_lead
            c = user.client
            lead, _ = create_lead({"first_name": user.first_name, "last_name": user.last_name, "email": user.email, "phone": c.phone,
                                   "country": c.country, "language": c.language, "preferred_channel": c.preferred_channel,
                                   "consent_call": c.consent_call, "consent_email": c.consent_email, "consent_whatsapp": c.consent_whatsapp,
                                   "source": "self registration", "client": c}, actor=user, source="self registration")
            if lead.owner_id and not c.owner_id:
                c.owner = lead.owner
                c.save(update_fields=["owner"])
        except Exception:
            pass
        login(request, user, backend="core.backends.EmailOrUsernameBackend")
        from .services import open_signup_demo
        demo = open_signup_demo(user.client, request)         # one demo account straight away; None if it could not be opened
        if demo:
            account, created = demo
            request.session[ONE_TIME_KEY] = sealed_for_session({"account_id": account.pk, "login": created.login,
                                                                "master": created.master_password, "investor": created.investor_password})
            money = f" with {account.demo_funded:,.0f} {account.currency} of practice money" if account.demo_funded else ""
            messages.success(request, f"Welcome. Your demo account is ready{money}: keep the login and passwords below. Next step: complete KYC to open a real account.")
            return redirect("client_account_created", pk=account.pk)
        messages.success(request, "Welcome. Next step: complete KYC, or open a demo account right away.")
        return redirect("client_home")
    return render(request, "clients/register.html", {"form": form, "ref": partner.code if partner else "", "partner": partner, "ref_invalid": ref_invalid, "ib_parent": ib_parent})


@client_required
def home(request):
    client = request.client
    accounts = client.accounts.select_related("group", "product")
    from promotions.models import BonusAward, BonusRule, PromoCard
    from trading.models import Contest, PammFund, Strategy
    cards = [c for c in PromoCard.objects.select_related("rule") if c.is_live]
    rules = [r for r in BonusRule.objects.filter(active=True) if r.is_live]
    from . import astro
    return render(request, "clients/home.html", {
        "client": client,
        "astro_on": astro.configured(),
        "default_kind": "real" if (not accounts or any(x.kind != "demo" and x.status == "active" for x in accounts)) else "demo",
        "accounts": accounts,
        "has_demo": client.accounts.filter(kind=TradingAccount.Kind.DEMO, status="active").exists(),
        "cards": cards,
        "rules": rules,
        "claimable": client.bonus_awards.filter(status=BonusAward.Status.CLAIMABLE).count(),
        "wallet_balance": __import__("clients.wallet", fromlist=["balance_of"]).balance_of(client),
        "hero": {"balance": sum((a.last_balance or 0) for a in accounts if a.kind == "live"), "equity": sum((a.last_equity or 0) for a in accounts if a.kind == "live"),
                 "credit": sum((a.last_credit or 0) for a in accounts if a.kind == "live"), "count": sum(1 for a in accounts if a.kind == "live")},
        "strategies": Strategy.objects.filter(status="active", public=True)[:3],
        "funds": PammFund.objects.filter(status="open").select_related("master_account")[:3],
        "contests": Contest.objects.exclude(status__in=["draft", "finished"])[:3],
        "live_accounts": [a for a in accounts if a.kind == TradingAccount.Kind.LIVE],
        "demo_accounts": [a for a in accounts if a.kind == TradingAccount.Kind.DEMO],
        "documents": client.documents.all(),
        "server_name": server_name(),
        "server_address": server_address(),
        "fake_backend": using_fake_backend(),
    })


def _kyc_automatic(request, client):
    """Sumsub decides: the client checks in on Sumsub's own page, the CRM asks for no documents, and Sumsub's answer approves or rejects."""
    from . import kyc_sumsub, sumsub
    if request.method == "POST":
        if request.POST.get("action") == "verify":
            try:
                return redirect(kyc_sumsub.begin(client, request=request))
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            except sumsub.SumsubError:
                log("sumsub_error", actor=request.user, client=client, request=request, detail="verification link not given")
                messages.error(request, "The verification page could not be opened. Please try again in a few minutes.")
        return redirect("client_kyc")
    if kyc_sumsub.needs_refresh(client):                # when the client comes back from Sumsub's page: ask for the answer at once
        kyc_sumsub.refresh(client, request=request)
        client.refresh_from_db()
    kyc_sumsub.finish_if_green(client, request=request)
    client.refresh_from_db()
    declined = client.kyc_status == Client.KYC.REJECTED and bool(client.kyc_reviewed_by_id)       # a person on the compliance team said no
    final = client.sumsub_answer == "RED" and client.sumsub_reject_type == "FINAL"
    return render(request, "clients/kyc_auto.html", {
        "client": client, "details_done": not application_missing(client), "missing": application_missing(client),
        "declined": declined, "final": final, "retry": client.kyc_status == Client.KYC.REJECTED and not declined and not final,
        "waiting": client.kyc_status == Client.KYC.PENDING and not (client.sumsub_answer == "GREEN"),
        "green_open": client.kyc_status == Client.KYC.PENDING and client.sumsub_answer == "GREEN",
    })


@client_required
def kyc(request):
    client = request.client
    from . import kyc_sumsub
    if kyc_sumsub.person_flow(client):
        return _kyc_automatic(request, client)
    form = KYCUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST":
        if "submit_for_review" in request.POST:
            still = verification.missing(client)
            if still:
                messages.error(request, "Still needed: " + ", ".join(still) + ".")
            else:
                submit_kyc(client, request=request)
                messages.success(request, "Sent. We are reviewing your documents and will get back to you soon.")
            return redirect("client_kyc")
        if client.documents.filter(uploaded_at__gte=timezone.now() - timezone.timedelta(days=1)).count() >= UPLOADS_PER_DAY:
            messages.error(request, "That is a lot of uploads for one day. Please try again tomorrow or contact support.")
            return redirect("client_kyc")
        if request.POST.get("section") == "face":
            return _face_check(request, client)
        back = request.FILES.get("back_file")
        if form.is_valid():
            if not _consented(request, client, form.cleaned_data.get("consent")):
                form.add_error("consent", "Consent is required before we can check your documents.")
            if back and not form.errors:
                try:
                    back = check_upload(back)
                except ValidationError as exc:
                    form.add_error("file", "Back side: " + " ".join(exc.messages))
            if not form.errors:
                doc = form.save(commit=False)
                doc.client = client
                doc.original_name = getattr(form.cleaned_data["file"], "name", "")[:255]
                doc.save()
                log("kyc_document_uploaded", actor=request.user, client=client, request=request, detail=doc.get_doc_type_display())
                if back:
                    other = KYCDocument.objects.create(client=client, doc_type=KYCDocument.Type.ID_BACK, file=back,
                                                       original_name=back.name[:255], expires_on=doc.expires_on)
                    log("kyc_document_uploaded", actor=request.user, client=client, request=request, detail=other.get_doc_type_display())
                    scan_document(other)
                found = scan_document(doc)
                messages.success(request, f"{doc.get_doc_type_display()} uploaded.")
                if found and not found.get("error"):
                    if not found["readable"]:
                        messages.error(request, "We could not read the text on it. Please take a sharper photo in good light, with the whole document in view.")
                    elif found["expired"]:
                        messages.error(request, "This document looks expired. Please upload a valid one.")
                    elif found["name_match"] == "no":
                        messages.info(request, "We could not find your name on it. Check that it is your own document and the photo is clear.")
                _send_when_complete(request, client)
                return redirect("client_kyc")
    parts = verification.done(client)
    return render(request, "clients/kyc.html", {
        "client": client, "form": form, "documents": client.documents.all(), "parts": parts, "total": 5,
        "details_done": not application_missing(client), "face_steps": verification.FACE_STEPS,
        "needs_consent": client.biometric_consent_at is None,
        "sumsub_face": _sumsub_face(client),
    })


def _sumsub_face(client) -> bool:
    """Show the button to Sumsub's live face check while Sumsub has the application and has not answered yet."""
    from . import kyc_sumsub
    return client.kyc_status == Client.KYC.PENDING and bool(client.sumsub_applicant_id) and not client.sumsub_answer and kyc_sumsub.person_flow(client)


def _consented(request, client, ticked) -> bool:
    if client.biometric_consent_at:
        return True
    if not ticked:
        return False
    client.biometric_consent_at = timezone.now()
    client.save(update_fields=["biometric_consent_at"])
    log("biometric_consent", actor=request.user, client=client, request=request)
    return True


def _send_when_complete(request, client) -> None:
    if verification.submit_if_complete(client, request=request):
        messages.success(request, "Everything is in. We are reviewing your documents and will get back to you soon.")


def _face_check(request, client):
    """The five camera photos, all or nothing."""
    photos = []
    for field, doc_type, _ in verification.FACE_STEPS:
        upload = request.FILES.get(field)
        try:
            if upload is None:
                raise ValidationError("A photo is missing.")
            upload = check_upload(upload)
            if upload.name.lower().endswith(".pdf"):
                raise ValidationError("The face check needs photos from the camera.")
        except ValidationError as exc:
            messages.error(request, "Please do the face check again. " + " ".join(exc.messages))
            return redirect("client_kyc")
        photos.append((doc_type, upload))
    if not _consented(request, client, request.POST.get("consent")):
        messages.error(request, "Consent is required before we can check your photos.")
        return redirect("client_kyc")
    for doc_type, upload in photos:
        KYCDocument.objects.create(client=client, doc_type=doc_type, file=upload, original_name=upload.name[:255])
    log("kyc_document_uploaded", actor=request.user, client=client, request=request, detail="face check, 5 photos")
    messages.success(request, "Face check done.")
    _send_when_complete(request, client)
    return redirect("client_kyc")


@client_required
def open_account_view(request, kind):
    client = request.client
    if kind not in (TradingAccount.Kind.LIVE, TradingAccount.Kind.DEMO):
        return redirect("client_home")
    if kind == TradingAccount.Kind.LIVE and not client.can_open_live:
        messages.error(request, "A live account needs approved KYC first.")
        return redirect("client_kyc")
    form = OpenAccountForm(request.POST or None, kind=kind, client=client)
    have = list(client.accounts.filter(kind=kind, status="active").values_list("login", flat=True))
    if len(have) >= MOST_ACCOUNTS[kind]:
        if kind == TradingAccount.Kind.DEMO:
            messages.error(request, f"You already have a demo account ({', '.join(str(n) for n in have)}). Each client can have one demo account.")
        else:
            messages.error(request, f"You already have {MOST_ACCOUNTS[kind]} accounts of this kind. Contact support if you need another.")
        return redirect("client_home")
    if request.method == "POST" and form.is_valid():
        try:
            account, created = open_account(
                client, form.cleaned_data["mapping"], form.cleaned_data["leverage"], kind, actor=None, request=request)
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, f"The account could not be opened: {exc}")
        else:
            if getattr(account, "removed_demos", None):
                messages.info(request, "Your demo account " + ", ".join(str(n) for n in account.removed_demos) + " was removed because you now have a live account.")
            request.session[ONE_TIME_KEY] = sealed_for_session({
                "account_id": account.pk, "login": created.login,
                "master": created.master_password, "investor": created.investor_password,
            })
            return redirect("client_account_created", pk=account.pk)
    return render(request, "clients/open_account.html", {
        "client": client, "form": form, "kind": kind, "kind_label": dict(TradingAccount.Kind.choices)[kind],
        "types": [{"m": m, "p": m.product, "symbols": symbols_of(m.group)} for m in form.fields["mapping"].queryset],
        "chosen": str(form["mapping"].value() or ""),
    })


def _needs_2fa(request) -> bool:
    """Password reveals need an authenticator (PRD 5A.6). Returns True when the user must set one up first."""
    if not getattr(settings, "CRM_REQUIRE_2FA", True):
        return False
    tf = getattr(request.user, "twofactor", None)
    if tf is None or not tf.enabled:
        request.session["otp_next"] = request.get_full_path()
        messages.info(request, "Set up an authenticator app first. MT5 passwords are only shown behind two-factor authentication.")
        return True
    return False


@client_required
def account_created(request, pk):
    """Shows the MT5 login and passwords exactly once, then forgets them."""
    account = get_object_or_404(TradingAccount, pk=pk, client=request.client)
    if _needs_2fa(request):
        return redirect("twofactor_setup")
    creds = from_session(request.session.pop(ONE_TIME_KEY, None))
    if not creds or creds.get("account_id") != account.pk:
        messages.info(request, "The passwords were shown once already. Use Reset password if you need new ones.")
        return redirect("client_home")
    log("credentials_shown", actor=request.user, client=request.client, account=account, request=request)
    return render(request, "clients/account_created.html", {
        "symbols": symbols_of(account.group), "account": account, "creds": creds, "server_name": server_name(), "server_address": server_address(),
    })


@client_required
@require_POST
def account_reset_password(request, pk):
    account = get_object_or_404(TradingAccount, pk=pk, client=request.client)
    if _needs_2fa(request):
        return redirect("twofactor_setup")
    investor = request.POST.get("which") == "investor"
    try:
        new = reset_password(account, actor=request.user, request=request, investor=investor)
    except ManagerServiceError as exc:
        messages.error(request, f"Password reset failed: {exc}")
        return redirect("client_home")
    return render(request, "clients/password_reset.html", {
        "account": account, "password": new, "investor": investor, "server_name": server_name(),
    })


@client_required
@require_POST
def account_refresh(request, pk):
    account = get_object_or_404(TradingAccount, pk=pk, client=request.client)
    try:
        refresh_account(account)
        messages.success(request, f"Balance for {account.login} refreshed.")
    except ManagerServiceError as exc:
        messages.error(request, f"Could not read the account from MT5: {exc}")
    return redirect("client_home")


# ---------------------------------------------------------------- money and balance view

from decimal import Decimal  # noqa: E402

from .forms import RequestTransactionForm  # noqa: E402
from .models import Transaction  # noqa: E402
from .mt5info import server_address, server_name  # noqa: E402
from .services import account_overview, request_transaction  # noqa: E402


def _default_deposit_method(client) -> str:
    """When a payment gateway is on, a deposit starts on it (the one in the client's own currency first), so the client is not left on the manual bank request that waits for the team."""
    from core import gateways
    on = [g for g in gateways.GATEWAYS if g.method in gateways.available_methods()]
    if not on:
        return "bank"
    mine = next((g for g in on if g.currency == (client.national_currency or "").upper()), None)
    return (mine or on[0]).method


def _money_gate(request, client):
    """Refuse a deposit or withdrawal request that is a repeat of the same page (double click, a slow network and a second press,
    the back button) or one of too many in an hour. Gives back a redirect to send the person to, or None to go on."""
    from django.core.cache import cache
    since = timezone.now() - timezone.timedelta(hours=1)
    recent = client.transactions.filter(requested_at__gte=since, type__in=["deposit", "withdrawal"]).exclude(method="internal").count()
    if recent >= settings.CRM_MONEY_REQUESTS_PER_HOUR:
        messages.error(request, "You have sent several requests in the last hour. Please look at the list below, or wait a little before sending another.")
        return redirect("client_money")
    key = request.POST.get("request_key", "")[:64]
    if key and not cache.add(f"money-key:{client.pk}:{key}", 1, 3600):       # add() says no when the key was already used
        messages.info(request, "We already received this request. You can see it in the list below, so please do not send it again.")
        return redirect("client_money")
    request._money_gate_done = True
    return None


@client_required
def money(request):
    client = request.client
    first_deposit = not client.accounts.filter(kind="live", status="active").exists()      # no real account yet: the deposit opens one
    opener = OpenAccountForm(request.POST or None, kind=TradingAccount.Kind.LIVE, client=client) if first_deposit else None
    data = request.POST or None
    if first_deposit and request.method == "POST":
        data = request.POST.copy()
        data["type"] = "deposit"
        form = RequestTransactionForm(data, client=client)
        form.fields["account"].required = False
        if form.is_valid() and opener.is_valid():
            gate = _money_gate(request, client)
            if gate:
                return gate
            try:
                account, created = open_account(client, opener.cleaned_data["mapping"], opener.cleaned_data["leverage"],
                                                TradingAccount.Kind.LIVE, actor=None, request=request)
            except (AccountRuleError, ManagerServiceError) as exc:
                messages.error(request, f"Your real account could not be opened, so the deposit was not made: {exc}")
            else:
                request.session[ONE_TIME_KEY] = sealed_for_session({"account_id": account.pk, "login": created.login,
                                                                    "master": created.master_password, "investor": created.investor_password})
                messages.info(request, f"Your real account {account.login} was opened for this deposit. Its login details: open the account on the Dashboard and use Reset password if you need new ones.")
                data["account"] = str(account.pk)
                first_deposit, opener = False, None
    if not (first_deposit and request.method == "POST"):
        form = RequestTransactionForm(data, client=client)
    if request.method == "POST" and not first_deposit and form.is_valid():
        d = form.cleaned_data
        gate = None if getattr(request, "_money_gate_done", False) else _money_gate(request, client)
        if gate:
            return gate
        try:
            tx = request_transaction(client, d["account"], d["type"], Decimal(d["amount"]), method=d["method"],
                                     reference=d["reference"], note=d["note"], promo_code=d.get("promo_code", ""), payout=d.get("payout"), actor=request.user, request=request)
        except (AccountRuleError, ManagerServiceError) as exc:
            messages.error(request, str(exc))
        else:
            if tx.method in ("rameepay", "xlink_vnd", "xlink_idr", "xlink_myr") and tx.type == "deposit":
                from . import rameepay_deposit, xlink_deposit
                back = request.build_absolute_uri(reverse("client_money"))
                try:
                    if tx.method == "rameepay":
                        order = rameepay_deposit.start_order(tx, return_url=back, actor=request.user, request=request)
                        amount_text = f"{order.inr_amount:,.2f} INR (rate {order.rate:.2f} INR for 1 USD)"
                    else:
                        order = xlink_deposit.start_order(tx, d.get("payin") or {}, return_url=back, actor=request.user, request=request)
                        amount_text = f"{order.local_amount:,.2f} {order.currency} (rate {order.rate:,.2f} {order.currency} for 1 USD)"
                except AccountRuleError as exc:
                    if tx.status == "pending":      # the method could not be used: do not leave a request waiting
                        tx.status, tx.staff_note = "rejected", "The payment gateway could not be used"
                        tx.save(update_fields=["status", "staff_note"])
                    messages.error(request, str(exc))
                    return redirect("client_money")
                messages.success(request, f"Your deposit of {tx.amount:.2f} USD is an order of {amount_text}. Complete the payment on the page that opens.")
                return redirect(order.payment_url)
            messages.success(request, f"{tx.get_type_display()} request of {tx.amount:.2f} {tx.currency} received. "
                             "Our team will process it and you will see the status here.")
            return redirect("client_money")
    from django.db.models import Sum as _Sum
    live_accounts = list(client.accounts.filter(kind="live", status="active").select_related("group"))
    done = client.transactions.filter(status="completed").exclude(account__kind="demo").exclude(method="internal")      # moves between own accounts are not deposits or withdrawals
    totals = {
        "balance": sum((a.last_balance or 0) for a in live_accounts),
        "deposited": done.filter(type="deposit").aggregate(s=_Sum("amount"))["s"] or 0,
        "withdrawn": done.filter(type="withdrawal").aggregate(s=_Sum("amount"))["s"] or 0,
        "pending": client.transactions.filter(status="pending").count(),
    }
    initial_type = request.POST.get("type") if request.method == "POST" else request.GET.get("type", "deposit")
    return render(request, "clients/money.html", {
        "client": client, "form": form, "request_key": uuid.uuid4().hex,
        "transactions": client.transactions.select_related("account")[:100],
        "has_live": client.accounts.filter(kind="live").exists(), "first_deposit": first_deposit, "opener": opener,
        "live_accounts": live_accounts, "totals": totals,
        "initial_type": "withdrawal" if initial_type == "withdrawal" and not first_deposit else "deposit",
        "gateway_methods": sorted(__import__("core.gateways", fromlist=["METHODS"]).METHODS),
        "on_methods": sorted(__import__("core.gateways", fromlist=["available_methods"]).available_methods()),
        "gateway_rates": __import__("json").dumps(_gateway_rates()),
        "selected_account": next((a.pk for a in live_accounts if str(a.pk) == (request.POST.get("account") if request.method == "POST" else request.GET.get("account"))), 0),
        "method_selected": (request.POST.get("method") if request.method == "POST" else None) or _default_deposit_method(client),
        "default_method": _default_deposit_method(client),
    })


@client_required
def account_detail(request, pk):
    account = get_object_or_404(TradingAccount, pk=pk, client=request.client)
    overview = account_overview(account)
    return render(request, "clients/account_detail.html", {
        "symbols": symbols_of(account.group),
        "account": account, "o": overview, "server_name": server_name(), "server_address": server_address(),
        "transactions": account.transactions.all()[:50],
        "national_currency": request.client.national_currency,
    })


def _name_locked(client) -> bool:
    """Once the documents are with the team, the name must stay the one on them."""
    return client.kyc_status in (Client.KYC.PENDING, Client.KYC.APPROVED)


@client_required
def profile(request):
    client = request.client
    if request.method == "POST":
        u = client.user
        if not _name_locked(client):
            u.first_name = request.POST.get("first_name", u.first_name)[:60]
            u.last_name = request.POST.get("last_name", u.last_name)[:60]
            u.save(update_fields=["first_name", "last_name"])
        client.phone = request.POST.get("phone", client.phone)[:40]
        client.language = request.POST.get("language", client.language)[:40]
        client.timezone = request.POST.get("timezone", client.timezone)[:40]
        client.national_currency = (request.POST.get("national_currency") or client.national_currency)[:3].upper()
        pc = request.POST.get("preferred_channel", "")
        client.preferred_channel = pc if pc in ("", "call", "email", "whatsapp") else client.preferred_channel
        for flag in ("consent_email", "consent_whatsapp", "consent_call", "statement_daily", "statement_weekly", "statement_monthly"):
            setattr(client, flag, request.POST.get(flag) == "on")
        client.save()
        log("profile_updated", actor=request.user, client=client, request=request)
        messages.success(request, "Profile saved.")
        return redirect("client_profile")
    return render(request, "clients/profile.html", {
        "client": client, "tf": getattr(request.user, "twofactor", None), "name_locked": _name_locked(client),
        "live_count": client.accounts.filter(kind="live").count(), "demo_count": client.accounts.filter(kind="demo").count(),
    })


# ---------------------------------------------------------------- live feed for the client's own accounts

from django.http import JsonResponse  # noqa: E402


@client_required
def accounts_live_json(request):
    """Balance, equity, credit, margin, floating P/L and open positions of the client's own accounts, read from MT5 now."""
    from mt5.manager_service import get_manager_service
    accounts = list(request.client.accounts.filter(status="active").select_related("group", "product"))
    only = request.GET.get("account")
    if only:
        accounts = [a for a in accounts if str(a.pk) == only]
    out = {"at": timezone.localtime().strftime("%H:%M:%S"), "accounts": [], "error": ""}
    try:
        with get_manager_service() as svc:
            states = svc.account_states([a.login for a in accounts if a.backend == svc.backend])
            for a in accounts:
                st = states.get(a.login)
                if st is None:
                    out["accounts"].append({"id": a.pk, "login": a.login, "error": "unavailable"})
                    continue
                pos = svc.positions(a.login)
                floating = round(sum(p.profit for p in pos), 2)
                a.last_balance, a.last_equity, a.last_credit, a.last_profit, a.last_synced_at = st.balance, st.equity, st.credit, floating, timezone.now()
                a.save(update_fields=["last_balance", "last_equity", "last_credit", "last_profit", "last_synced_at"])
                out["accounts"].append({
                    "id": a.pk, "login": a.login, "kind": a.get_kind_display(), "demo": a.kind == "demo", "balance": round(st.balance, 2), "credit": round(st.credit, 2),
                    "equity": round(st.equity, 2), "margin": round(st.margin, 2), "margin_free": round(st.margin_free, 2),
                    "margin_level": round(100.0 * st.equity / st.margin, 1) if st.margin > 0 else None, "floating": floating,
                    "positions": [{"ticket": p.ticket, "symbol": p.symbol, "side": p.side, "lots": round(p.volume_lots, 2), "open": p.price_open,
                                   "current": p.price_current, "swap": round(p.swap, 2), "profit": round(p.profit, 2),
                                   "opened": p.opened.strftime("%d %b %H:%M") if p.opened else ""} for p in pos],
                })
    except ManagerServiceError as exc:
        out["error"] = str(exc)
    return JsonResponse(out)


@client_required
def my_summary(request):
    """One page for the client: all accounts combined, live from MT5, plus 30-day totals."""
    import time as _time
    from collections import defaultdict
    from mt5.manager_service import get_manager_service
    client = request.client
    accounts = list(client.accounts.filter(status="active").select_related("group", "product"))
    now = int(_time.time())
    rows, per_symbol, error = [], defaultdict(lambda: {"positions": 0, "buy": 0.0, "sell": 0.0, "profit": 0.0, "swap": 0.0}), ""
    totals = {"balance": 0.0, "credit": 0.0, "equity": 0.0, "floating": 0.0, "positions": 0, "closed": 0.0, "swap": 0.0, "commission": 0.0,
              "deposits": 0.0, "withdrawals": 0.0, "trades": 0}
    try:
        with get_manager_service() as svc:
            states = svc.account_states([a.login for a in accounts if a.backend == svc.backend])
            for a in accounts:
                st = states.get(a.login)
                if st is None:
                    rows.append({"account": a, "error": "unavailable"})
                    continue
                pos = svc.positions(a.login)
                deals = svc.deals(a.login, now - 30 * 86400, now + 86400)
                trades = [d for d in deals if d.action in (0, 1) and d.entry in (1, 2, 3)]
                r = {"account": a, "balance": st.balance, "credit": st.credit, "equity": st.equity, "margin_free": st.margin_free,
                     "floating": round(sum(p.profit for p in pos), 2), "positions": len(pos), "trades": len(trades),
                     "closed": round(sum(d.profit for d in trades), 2), "swap": round(sum(d.swap for d in deals if d.action in (0, 1)), 2),
                     "commission": round(sum(d.commission for d in deals if d.action in (0, 1)), 2),
                     "deposits": round(sum(d.profit for d in deals if d.action == 2 and d.profit > 0), 2),
                     "withdrawals": round(-sum(d.profit for d in deals if d.action == 2 and d.profit < 0), 2)}
                rows.append(r)
                for k in ("balance", "credit", "equity", "floating", "positions", "closed", "swap", "commission", "deposits", "withdrawals", "trades"):
                    if a.kind != "demo":   # practice money is listed per account but never added to the totals
                        totals[k] += r[k]
                for p in pos:
                    s = per_symbol[p.symbol]
                    s["positions"] += 1; s["buy" if p.side == "buy" else "sell"] += p.volume_lots; s["profit"] += p.profit; s["swap"] += p.swap
                a.last_balance, a.last_equity, a.last_credit, a.last_profit, a.last_synced_at = st.balance, st.equity, st.credit, r["floating"], timezone.now()
                a.save(update_fields=["last_balance", "last_equity", "last_credit", "last_profit", "last_synced_at"])
    except ManagerServiceError as exc:
        error = str(exc)
    symbols = sorted(({"symbol": k, **v, "net": round(v["buy"] - v["sell"], 2)} for k, v in per_symbol.items()), key=lambda s: -abs(s["profit"]))
    totals = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in totals.items()}
    totals["result"] = round(totals["closed"] + totals["swap"] + totals["commission"], 2)
    return render(request, "clients/summary.html", {"client": client, "rows": rows, "symbols": symbols, "totals": totals, "error": error,
                                                     "national_currency": client.national_currency})


@client_required
def web_terminal(request):
    """The broker's MetaTrader 5 web terminal inside the client area. The MT5 password is typed into MetaTrader's page, never into the CRM."""
    from core.models import Setting
    url = Setting.get("webterminal_url").strip()
    if not url.lower().startswith("https://"):
        url = ""
    accounts = list(request.client.accounts.filter(status="active").order_by("kind", "-created_at"))
    wanted = request.GET.get("login", "")
    selected = next((a for a in accounts if str(a.login) == wanted), accounts[0] if accounts else None)
    if url and selected:   # MetaTrader's page fills in the login number from this; the password is never passed
        url += ("&" if "?" in url else "?") + f"login={int(selected.login)}"
    return render(request, "clients/terminal.html", {"terminal_url": url, "accounts": accounts, "selected": selected, "server_name": server_name()})


@client_required
def wallet_page(request):
    from decimal import InvalidOperation
    from . import wallet
    client = request.client
    accounts = list(client.accounts.filter(kind="live", status="active"))
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "preference" and request.POST.get("reward_to") in ("wallet", "mt5"):
            client.reward_to = request.POST["reward_to"]
            client.save(update_fields=["reward_to"])
            log("reward_destination", actor=request.user, client=client, request=request, detail=client.reward_to)
            messages.success(request, "Saved.")
        elif action == "transfer":
            by_id = {str(a.pk): a for a in accounts}
            source, target = request.POST.get("from_id", ""), request.POST.get("to_id", "")
            try:
                if source == target:
                    raise AccountRuleError("Choose two different places.")
                if source == "wallet" and target in by_id:
                    wallet.move_to_account(client, by_id[target], Decimal(request.POST.get("amount", "").strip()), actor=request.user, request=request)
                elif source in by_id and target == "wallet":
                    wallet.move_to_wallet(client, by_id[source], request.POST.get("amount", ""), actor=request.user, request=request)
                elif source in by_id and target in by_id:
                    wallet.transfer_between_accounts(client, by_id[source], by_id[target], request.POST.get("amount", ""), actor=request.user, request=request)
                else:
                    raise AccountRuleError("Choose where the money comes from and where it goes.")
            except InvalidOperation:
                messages.error(request, "Enter an amount.")
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"{Decimal(request.POST.get('amount', '0').strip()):.2f} USD moved.")
        elif action == "move":
            account = next((a for a in accounts if str(a.pk) == request.POST.get("account_id")), None)
            try:
                amount = Decimal(request.POST.get("amount", "").strip())
                if not amount.is_finite() or account is None:
                    raise InvalidOperation
                wallet.move_to_account(client, account, amount, actor=request.user, request=request)
            except InvalidOperation:
                messages.error(request, "Choose a real account and enter an amount.")
            except AccountRuleError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"{amount:.2f} USD moved to MT5 account {account.login}.")
        return redirect("client_wallet")
    moves = client.transactions.filter(method="internal").exclude(type__in=("credit_in", "credit_out", "bonus", "adjustment", "ib_commission")).select_related("account")
    return render(request, "clients/wallet.html", {"client": client, "balance": wallet.balance_of(client), "accounts": accounts,
                                                   "entries": client.wallet_entries.all()[:100], "moves": moves.filter(reference__regex=r"^(to |from |wallet|TF-)")[:20]})


def _gateway_rates() -> dict:
    """{method: {rate, currency}} for the live preview of what the client will pay."""
    from core import gateways, rates
    out = {}
    for g in gateways.GATEWAYS:
        r = rates.rate_for(g.currency)
        if r is not None:
            out[g.method] = {"rate": float(r), "currency": g.currency}
    return out


@client_required
def accept_terms(request):
    """First login of a client who was brought in from MT5: read and accept the agreement, risk disclosure and privacy policy."""
    client = request.client
    if client.terms_accepted_at is not None:
        return redirect("post_login")
    if request.method == "POST":
        if request.POST.get("accept") != "on":
            messages.error(request, "Tick the box to continue.")
        else:
            client.terms_accepted_at = timezone.now()
            client.save(update_fields=["terms_accepted_at"])
            log("terms_accepted", actor=request.user, client=client, request=request, detail="accepted on first login after the MT5 import")
            return redirect("post_login")
    return render(request, "clients/accept_terms.html", {"client": client})
