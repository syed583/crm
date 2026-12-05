from django.contrib import admin

from . import models as m

for model in (m.Contest, m.ContestEntry, m.Strategy, m.Subscription, m.CopyEvent, m.FeeSettlement, m.PammFund, m.PammInvestment):
    admin.site.register(model)
