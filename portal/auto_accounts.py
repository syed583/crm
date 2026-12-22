"""Auto Accounts: the account types clients can open, shown as cards (one card per MT5 group that is mapped to a product).

Nothing new is stored here. A card is a Group mapping row: the product gives the name, spread and ticks, the mapping says live or demo,
the leverage and whether new accounts may be opened. "Assigned IBs" are the IBs that were given this type on the IB page."""
from django.contrib import messages
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from clients import login_series
from clients.models import log
from core.decorators import money_role_required
from core.parsing import safe_int, safe_next
from ib.models import IBProfile
from mt5.models import MAX_LEVERAGE, GroupMapping, LeverageOption, MT5Group, ProductTier


def add_context():
    """What the Add Account Type popup needs, for every page that shows it."""
    return {"at_products": ProductTier.objects.filter(active=True),
            "at_free_groups": GroupMapping.objects.filter(Q(product__isnull=True) | ~Q(kind__in=("live", "demo")), group__present_in_last_import=True).select_related("group").order_by("group__name")}


def _cards(request):
    g = request.GET
    qs = (GroupMapping.objects.filter(kind__in=("live", "demo"), product__isnull=False)
          .select_related("group", "product", "default_leverage").order_by("product__sort_order", "product__name", "group__name"))
    q = (g.get("q") or "").strip()[:80]
    if q:
        qs = qs.filter(Q(product__name__icontains=q) | Q(group__name__icontains=q) | Q(product__description__icontains=q))
    if g.get("state") == "on":
        qs = qs.filter(open_for_new_accounts=True)
    elif g.get("state") == "off":
        qs = qs.filter(open_for_new_accounts=False)
    if g.get("kind") in ("live", "demo"):
        qs = qs.filter(kind=g["kind"])
    cards = list(qs)
    ibs_of = {}
    for ib_id, map_id in IBProfile.account_types.through.objects.filter(groupmapping_id__in=[m.pk for m in cards]).values_list("ibprofile_id", "groupmapping_id"):
        ibs_of.setdefault(map_id, []).append(ib_id)
    names = {i.pk: (i.client.full_name or i.code) for i in IBProfile.objects.filter(pk__in={x for v in ibs_of.values() for x in v}).select_related("client__user")}
    series = login_series.live_series()
    for m in cards:
        m.ib_ids = ibs_of.get(m.pk, [])
        m.ib_names = [names[i] for i in m.ib_ids if i in names]
        m.leverage_text = f"1:{m.default_leverage.value}" if m.default_leverage_id else (f"1:{m.product.max_leverage}" if m.product.max_leverage else "group default")
        m.series_text = f"{series[0]}-{series[1]}" if series and m.kind == "live" else "-"
    return cards, q


@money_role_required
def auto_accounts(request):
    if request.method == "POST":
        return _post(request)
    cards, q = _cards(request)
    series = login_series.live_series()
    return render(request, "portal/auto_accounts.html", {
        "cards": cards, "q": q, "state": request.GET.get("state", ""), "kind": request.GET.get("kind", ""),
        "filtered": any(request.GET.get(k) for k in ("q", "state", "kind")),
        **add_context(), "products": ProductTier.objects.filter(active=True), "leverages": LeverageOption.objects.filter(active=True, value__lte=MAX_LEVERAGE),
        "free_groups": GroupMapping.objects.filter(Q(product__isnull=True) | ~Q(kind__in=("live", "demo")), group__present_in_last_import=True).select_related("group").order_by("group__name"),
        "all_ibs": [{"pk": i.pk, "code": i.code, "name": i.client.full_name or i.code}
                    for i in IBProfile.objects.filter(status=IBProfile.Status.ACTIVE).select_related("client__user").order_by("code")],
        "live_series": f"{series[0]}-{series[1]}" if series else "",
    })


@require_POST
def _post(request):
    back = safe_next(request, request.path)
    action = request.POST.get("action")
    if action == "add":
        m = GroupMapping.objects.filter(pk=safe_int(request.POST.get("mapping"), 0)).select_related("group").first()
        if request.POST.get("product") == "new":
            name = (request.POST.get("new_name") or "").strip()[:60]
            if not name:
                messages.error(request, "Write the name of the new product.")
                return redirect(back)
            if ProductTier.objects.filter(name__iexact=name).exists():
                messages.error(request, f"A product called {name} already exists. Pick it from the list.")
                return redirect(back)
            if m is None or request.POST.get("kind") not in ("live", "demo"):
                messages.error(request, "Choose the MT5 group and live or demo.")
                return redirect(back)
            product = ProductTier.objects.create(name=name, description=(request.POST.get("new_description") or "").strip()[:200], spread_label=(request.POST.get("new_spread") or "").strip()[:40],
                                                 min_deposit=max(safe_int(request.POST.get("new_min_deposit"), 0), 0), features=(request.POST.get("new_features") or "").strip(),
                                                 sort_order=(ProductTier.objects.aggregate(top=Max("sort_order"))["top"] or 0) + 1)
            log("product_created", actor=request.user, request=request, detail=f"{product.name} (from the Add Account Type popup)")
        else:
            product = ProductTier.objects.filter(pk=safe_int(request.POST.get("product"), 0), active=True).first()
        if m is None or product is None or request.POST.get("kind") not in ("live", "demo"):
            messages.error(request, "Choose the MT5 group, the product and live or demo.")
            return redirect(back)
        m.product, m.kind, m.open_for_new_accounts, m.updated_by = product, request.POST["kind"], request.POST.get("enabled") == "on", request.user
        m.save()
        log("auto_account_added", actor=request.user, request=request, detail=f"{m.group.name} -> {product.name} ({m.kind})")
        messages.success(request, f"{product.name} added on {m.group.name}.")
        return redirect(back)
    m = get_object_or_404(GroupMapping.objects.select_related("group", "product"), pk=safe_int(request.POST.get("mapping"), 0))
    if action == "toggle":
        m.open_for_new_accounts = not m.open_for_new_accounts
        m.updated_by = request.user
        m.save(update_fields=["open_for_new_accounts", "updated_by", "updated_at"])
        log("auto_account_toggled", actor=request.user, request=request, detail=f"{m.group.name} {'enabled' if m.open_for_new_accounts else 'disabled'}")
        messages.success(request, f"{m.product.name if m.product_id else m.group.name} is now {'enabled' if m.open_for_new_accounts else 'disabled'} for new accounts.")
    elif action == "save":
        product = ProductTier.objects.filter(pk=safe_int(request.POST.get("product"), 0), active=True).first()
        if product is None:
            messages.error(request, "Choose a product.")
            return redirect(back)
        leverage = LeverageOption.objects.filter(pk=safe_int(request.POST.get("leverage"), 0), active=True, value__lte=MAX_LEVERAGE).first()
        m.product, m.default_leverage, m.open_for_new_accounts, m.updated_by = product, leverage, request.POST.get("enabled") == "on", request.user
        if request.POST.get("book") in ("A", "B", "mixed", ""):
            m.book = request.POST["book"]
        m.save()
        chosen = set(IBProfile.objects.filter(pk__in=[safe_int(v, 0) for v in request.POST.getlist("ibs")]).values_list("pk", flat=True))
        had = set(IBProfile.account_types.through.objects.filter(groupmapping_id=m.pk).values_list("ibprofile_id", flat=True))
        through = IBProfile.account_types.through
        through.objects.filter(groupmapping_id=m.pk, ibprofile_id__in=had - chosen).delete()
        through.objects.bulk_create([through(ibprofile_id=i, groupmapping_id=m.pk) for i in chosen - had])
        log("auto_account_changed", actor=request.user, request=request, detail=f"{m.group.name}: {product.name}, {'enabled' if m.open_for_new_accounts else 'disabled'}, {len(chosen)} IB(s)")
        messages.success(request, f"{product.name} on {m.group.name} saved.")
    else:
        messages.error(request, "Nothing to do.")
    return redirect(back)
