from django.contrib import admin

from .models import BonusAward, BonusRule, PromoCard

admin.site.register(BonusRule)
admin.site.register(BonusAward)
admin.site.register(PromoCard)
