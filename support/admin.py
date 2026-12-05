from django.contrib import admin

from .models import Ticket, TicketMessage


class MessageInline(admin.TabularInline):
    model = TicketMessage
    extra = 0


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = ("__str__", "client", "status", "priority", "channel", "assigned_to", "updated_at")
    list_filter = ("status", "priority", "channel")
    inlines = [MessageInline]
