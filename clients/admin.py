from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from .models import AuditLog, Client, KYCDocument, TradingAccount


class KYCDocumentInline(admin.TabularInline):
    model = KYCDocument
    extra = 0
    readonly_fields = ("file", "original_name", "uploaded_at")


class TradingAccountInline(admin.TabularInline):
    model = TradingAccount
    extra = 0
    readonly_fields = ("login", "group", "kind", "leverage", "backend", "created_at")
    can_delete = False


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("__str__", "email", "country", "kyc_status", "created_at")
    list_filter = ("kyc_status", "country")
    search_fields = ("user__first_name", "user__last_name", "user__email", "user__username")
    inlines = [KYCDocumentInline, TradingAccountInline]
    readonly_fields = ("sumsub_why", "open_in_crm")

    @admin.display(description="Why Sumsub rejected")
    def sumsub_why(self, obj):
        """Sumsub's reason in plain words, as on the CRM client page (the CRM page is where a person approves after a RED)."""
        from . import kyc_sumsub
        if not obj.pk or obj.sumsub_answer != "RED":
            return "Sumsub has not rejected this client." if obj.pk and obj.sumsub_applicant_id else "Not sent to Sumsub."
        why = kyc_sumsub.explain(obj.sumsub_note, obj.sumsub_reject_type)
        parts = []
        if why["comment"]:
            parts.append(format_html("<p>Sumsub says: &ldquo;{}&rdquo;</p>", why["comment"]))
        if why["codes"]:
            parts.append(format_html("<ul>{}</ul>", format_html_join("", "<li><strong>{}</strong>: {}</li>", ((c["code"], c["meaning"]) for c in why["codes"]))))
        if why["type_text"]:
            parts.append(format_html("<p>{}</p>", why["type_text"]))
        return format_html("{}", format_html_join("", "{}", ((p,) for p in parts))) if parts else "Sumsub gave no reason with this answer."

    @admin.display(description="CRM page")
    def open_in_crm(self, obj):
        if not obj.pk:
            return "-"
        return format_html('<a class="button" href="{}">Open in the CRM (read the reason, approve after a Sumsub RED)</a>', reverse("staff_client_detail", args=[obj.pk]))


@admin.register(TradingAccount)
class TradingAccountAdmin(admin.ModelAdmin):
    list_display = ("login", "client", "kind", "group", "leverage", "status", "backend", "created_at")
    list_filter = ("kind", "status", "backend")
    search_fields = ("login", "client__user__email")


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("at", "action", "actor", "client", "account", "detail")
    list_filter = ("action",)
    readonly_fields = [f.name for f in AuditLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False          # the audit trail can never be deleted from the admin, not even by a superuser
