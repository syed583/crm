from django.urls import path

from . import views, legal, telegram_views

urlpatterns = [
    path("account/2fa/setup/", views.twofactor_setup, name="twofactor_setup"),
    path("account/2fa/verify/", views.twofactor_verify, name="twofactor_verify"),
    path("settings/general/", views.settings_general, name="settings_general"),
    path("settings/legal/", legal.edit, name="legal_edit"),
    path("legal/<slug:slug>/", legal.page, name="legal_page"),
    path("telegram/", telegram_views.telegram_page, name="telegram_page"),
    path("telegram/status/", telegram_views.telegram_status, name="telegram_status"),
    path("settings/users/", views.staff_users, name="staff_users"),
]
