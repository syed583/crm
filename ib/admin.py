from django.contrib import admin

from .models import IBCommission, IBPayout, IBPlan, IBProfile

admin.site.register(IBPlan)
admin.site.register(IBProfile)
admin.site.register(IBCommission)
admin.site.register(IBPayout)
