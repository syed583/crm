from django.contrib import admin

from .models import Setting, TwoFactor


@admin.register(Setting)
class SettingAdmin(admin.ModelAdmin):
    list_display = ("key", "value", "updated_at")


@admin.register(TwoFactor)
class TwoFactorAdmin(admin.ModelAdmin):
    list_display = ("user", "confirmed_at", "created_at")
    readonly_fields = ("secret",)
