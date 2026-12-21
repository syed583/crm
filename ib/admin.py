from django.contrib import admin

from .models import ContractSize, IBAssignment, IBCommission, IBInvitation, IBParentLink, IBPayout, IBPlan, IBProfile

admin.site.register(IBPlan)
admin.site.register(IBProfile)
admin.site.register(IBCommission)
admin.site.register(IBPayout)
admin.site.register(IBAssignment)
admin.site.register(IBParentLink)
admin.site.register(IBInvitation)
admin.site.register(ContractSize)
