from django.contrib import admin

from .models import Setting, TwoFactor

_each_context = admin.site.each_context


def _each_context_with_status(request):
    """The Database admin start page also shows what is switched on (payments, Sumsub); other admin pages are left as they are."""
    context = _each_context(request)
    match = getattr(request, "resolver_match", None)
    if match is not None and match.url_name == "index" and match.namespace == "admin":
        try:
            from .ops_status import ops_status
            context["ops"] = ops_status()
        except Exception:                       # the start page must open even if a status cannot be read
            context["ops"] = None
    return context


admin.site.each_context = _each_context_with_status


@admin.register(Setting)
class SettingAdmin(admin.ModelAdmin):
    list_display = ("key", "value", "updated_at")


@admin.register(TwoFactor)
class TwoFactorAdmin(admin.ModelAdmin):
    list_display = ("user", "confirmed_at", "created_at")
    readonly_fields = ("secret",)
