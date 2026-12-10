from django.contrib import admin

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
