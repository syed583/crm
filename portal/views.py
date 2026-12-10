from core.parsing import safe_next
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from core.parsing import safe_int
from clients.decorators import staff_required
from core.decorators import money_role_required, role_required
from django.db.models import Count, Q, Sum
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from mt5.importer import ImportError_, fetch_live, import_groups, load_verified_json, record_failure
from mt5.models import GroupMapping, ImportRun, LeverageOption, MT5Group, ProductTier

from .forms import GroupFilterForm, GroupMappingFormSet, LeverageFormSet, ProductFormSet

PAGE_SIZE = 60


@staff_required
def dashboard(request):
    groups = MT5Group.objects.filter(present_in_last_import=True)
    mappings = GroupMapping.objects.filter(group__present_in_last_import=True)
    stats = {
        "groups": groups.count(),
        "accounts": groups.aggregate(n=Sum("account_count"))["n"] or 0,
        "open_positions": groups.aggregate(n=Sum("open_positions"))["n"] or 0,
        "mapped": sum(1 for m in mappings.select_related("group") if m.is_mapped),
        "open_for_new": mappings.filter(open_for_new_accounts=True).count(),
        "non_usd": groups.exclude(currency="USD").count(),
    }
    stats["unmapped"] = stats["groups"] - stats["mapped"]
    by_kind = mappings.values("kind").annotate(n=Count("id")).order_by("kind")
    kind_labels = dict(GroupMapping.Kind.choices)
    by_product = mappings.filter(product__isnull=False).values("product__name").annotate(
        n=Count("id"), accounts=Sum("group__account_count")).order_by("product__sort_order")
    from django.db.models import Sum as _Sum
    from clients.models import Client, Transaction
    finance = {
        "clients": Client.objects.count(),
        "kyc_pending": Client.objects.filter(kyc_status="pending").count(),
        "tx_pending": Transaction.objects.filter(status="pending").count(),
        "deposits": Transaction.objects.filter(type="deposit", status="completed").exclude(account__kind="demo").aggregate(s=_Sum("amount"))["s"] or 0,
        "withdrawals": Transaction.objects.filter(type="withdrawal", status="completed").exclude(account__kind="demo").aggregate(s=_Sum("amount"))["s"] or 0,
    }
    from django.utils import timezone as _tz
    from sales.models import Lead, Task
    from sales.services import expiring_documents
    from support.models import Ticket
    from core.models import Setting
    now = _tz.now()
    work = {
        "new_leads_week": Lead.objects.filter(created_at__gte=now - _tz.timedelta(days=7)).count(),
        "my_overdue": Task.objects.filter(assigned_to=request.user, done=False, due_at__lt=now).count(),
        "my_today": Task.objects.filter(assigned_to=request.user, done=False, due_at__gte=now, due_at__lt=now.replace(hour=23, minute=59)).count(),
        "tickets_waiting": sum(1 for t in Ticket.objects.exclude(status="closed") if t.needs_reply),
        "docs_expiring": expiring_documents(int(Setting.get("kyc_expiry_alert_days") or 30)).count(),
    }
    return render(request, "portal/dashboard.html", {
        "work": work,
        "finance": finance,
        "stats": stats,
        "by_kind": [(kind_labels.get(r["kind"], r["kind"]), r["n"]) for r in by_kind],
        "by_product": by_product,
        "last_import": ImportRun.objects.first(),
        "recent_imports": ImportRun.objects.all()[:5],
        "new_groups": __import__("mt5.sync", fromlist=["new_groups_waiting"]).new_groups_waiting(),
    })


def _filtered_mappings(form):
    qs = GroupMapping.objects.select_related("group", "product", "default_leverage")
    if not form.is_valid():
        return qs
    q = form.cleaned_data.get("q")
    kind = form.cleaned_data.get("kind")
    status = form.cleaned_data.get("status")
    if q:
        qs = qs.filter(group__name__icontains=q)
    if kind:
        qs = qs.filter(kind=kind)
    if status == "unmapped":
        qs = qs.filter(Q(product__isnull=True) | Q(kind=GroupMapping.Kind.UNASSIGNED))
    elif status == "mapped":
        qs = qs.filter(product__isnull=False).exclude(kind=GroupMapping.Kind.UNASSIGNED)
    elif status == "with_accounts":
        qs = qs.filter(group__account_count__gt=0)
    elif status == "gone":
        qs = qs.filter(group__present_in_last_import=False)
    if status != "gone":
        qs = qs.filter(group__present_in_last_import=True)
    return qs


@money_role_required
def group_mapping(request):
    filter_form = GroupFilterForm(request.GET or None)
    qs = _filtered_mappings(filter_form)
    total = qs.count()
    page = safe_int(request.GET.get("page"), 1, 1)
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    page = min(page, pages)
    # a formset re-orders its queryset, which Django forbids on a sliced one, so page by primary key
    page_ids = list(qs.values_list("pk", flat=True)[(page - 1) * PAGE_SIZE: page * PAGE_SIZE])
    page_qs = qs.filter(pk__in=page_ids)

    if request.method == "POST" and request.POST.get("bulk") == "1":
        # apply one or more values to every group in the current filter (all pages), leaving blank fields untouched
        changes = {}
        if request.POST.get("bulk_kind"):
            changes["kind"] = request.POST["bulk_kind"]
        if request.POST.get("bulk_book") in ("A", "B", "mixed", "none"):
            changes["book"] = "" if request.POST["bulk_book"] == "none" else request.POST["bulk_book"]
        if request.POST.get("bulk_product"):
            changes["product_id"] = None if request.POST["bulk_product"] == "none" else safe_int(request.POST["bulk_product"], 0) or None
        if request.POST.get("bulk_open") in ("yes", "no"):
            changes["open_for_new_accounts"] = request.POST["bulk_open"] == "yes"
        if request.POST.get("bulk_leverage"):
            changes["default_leverage_id"] = None if request.POST["bulk_leverage"] == "none" else safe_int(request.POST["bulk_leverage"], 0) or None
        if not changes:
            messages.error(request, "Choose at least one value to apply.")
        else:
            n = qs.update(updated_by=request.user, **changes)
            from clients.models import log
            log("group_mapping_bulk", actor=request.user, request=request, detail=f"{n} groups: {changes} (filter {request.GET.urlencode()})")
            messages.success(request, f"Applied to {n} group(s): " + ", ".join(f"{k}={v}" for k, v in changes.items()))
        return redirect(request.get_full_path())

    if request.method == "POST":
        formset = GroupMappingFormSet(request.POST, queryset=page_qs)
        if formset.is_valid():
            changed = 0
            for f in formset:
                if f.instance.pk and f.has_changed():
                    obj = f.save(commit=False)
                    obj.updated_by = request.user
                    obj.save()
                    changed += 1
            messages.success(request, f"Saved {changed} mapping change(s)." if changed else "No changes to save.")
            return redirect(request.get_full_path())
        messages.error(request, "Some rows could not be saved. Check the highlighted fields.")
    else:
        formset = GroupMappingFormSet(queryset=page_qs)

    # pair each form with its group for the template
    rows = [(f, f.instance.group) for f in formset if f.instance.pk]
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "portal/groups.html", {
        "filter_form": filter_form,
        "formset": formset,
        "rows": rows,
        "total": total,
        "page": page,
        "pages": pages,
        "page_range": range(1, pages + 1),
        "base_query": query.urlencode(),
        "last_import": ImportRun.objects.filter(ok=True).first(),
        "json_path": Path(settings.MT5_GROUPS_JSON).name,
        "products": ProductTier.objects.filter(active=True),
        "leverages": LeverageOption.objects.filter(active=True),
        "kinds": GroupMapping.Kind.choices,
        "filtered_accounts": sum(m.group.account_count for m in qs),
    })


@role_required('Owner')
def leverage_settings(request):
    if request.method == "POST":
        formset = LeverageFormSet(request.POST, queryset=LeverageOption.objects.all())
        if formset.is_valid():
            formset.save()
            messages.success(request, "Leverage options saved.")
            return redirect("leverage_settings")
    else:
        formset = LeverageFormSet(queryset=LeverageOption.objects.all())
    return render(request, "portal/leverage.html", {"formset": formset})


@role_required('Owner')
def product_settings(request):
    if request.method == "POST":
        formset = ProductFormSet(request.POST, queryset=ProductTier.objects.all())
        if formset.is_valid():
            formset.save()
            messages.success(request, "Products saved.")
            return redirect("product_settings")
    else:
        formset = ProductFormSet(queryset=ProductTier.objects.all())
    return render(request, "portal/products.html", {"formset": formset})


@money_role_required
@require_POST
def run_import(request):
    source = request.POST.get("source", "json")
    try:
        data = fetch_live() if source == "live" else load_verified_json(Path(settings.MT5_GROUPS_JSON))
        run = import_groups(data, source, user=request.user)
        messages.success(request, run.message)
    except ImportError_ as exc:
        record_failure(source, str(exc), user=request.user)
        messages.error(request, f"Import failed: {exc}")
    return redirect(safe_next(request, "group_mapping"))
