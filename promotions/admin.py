from django.contrib import admin

from .models import BonusAward, BonusRule

admin.site.register(BonusRule)
admin.site.register(BonusAward)
