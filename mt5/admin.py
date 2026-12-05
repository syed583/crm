from django.contrib import admin

from .models import GroupMapping, ImportRun, LeverageOption, MT5Group, ProductTier


@admin.register(LeverageOption)
class LeverageOptionAdmin(admin.ModelAdmin):
    list_display = ("value", "active", "sort_order")
    list_editable = ("active", "sort_order")


@admin.register(ProductTier)
class ProductTierAdmin(admin.ModelAdmin):
    list_display = ("name", "description", "active", "sort_order")
    list_editable = ("active", "sort_order")


class GroupMappingInline(admin.StackedInline):
    model = GroupMapping
    can_delete = False


@admin.register(MT5Group)
class MT5GroupAdmin(admin.ModelAdmin):
    list_display = ("name", "currency", "account_count", "open_positions", "present_in_last_import", "last_seen")
    list_filter = ("currency", "present_in_last_import")
    search_fields = ("name",)
    readonly_fields = [f.name for f in MT5Group._meta.fields]
    inlines = [GroupMappingInline]

    def has_add_permission(self, request):
        return False  # groups come from the server, never typed in


@admin.register(GroupMapping)
class GroupMappingAdmin(admin.ModelAdmin):
    list_display = ("group", "product", "kind", "book", "default_leverage", "open_for_new_accounts", "updated_at")
    list_filter = ("kind", "book", "product", "open_for_new_accounts")
    search_fields = ("group__name",)
    autocomplete_fields = ("group",)


@admin.register(ImportRun)
class ImportRunAdmin(admin.ModelAdmin):
    list_display = ("ran_at", "source", "ok", "group_count", "account_count", "new_groups", "ran_by")
    readonly_fields = [f.name for f in ImportRun._meta.fields]
