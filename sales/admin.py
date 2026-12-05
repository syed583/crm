from django.contrib import admin

from .models import Activity, AssignmentRule, Lead, MessageTemplate, ScoringRule, Stage, Task

admin.site.register(Stage)
admin.site.register(AssignmentRule)
admin.site.register(ScoringRule)
admin.site.register(MessageTemplate)


@admin.register(Lead)
class LeadAdmin(admin.ModelAdmin):
    list_display = ("__str__", "email", "phone", "country", "source", "stage", "owner", "score", "created_at")
    list_filter = ("stage", "source", "owner")
    search_fields = ("first_name", "last_name", "email", "phone")


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "due_at", "assigned_to", "done", "lead", "client")
    list_filter = ("done", "assigned_to")


@admin.register(Activity)
class ActivityAdmin(admin.ModelAdmin):
    list_display = ("created_at", "type", "subject", "lead", "client", "created_by")
    list_filter = ("type",)
