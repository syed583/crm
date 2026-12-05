from django.urls import path

from . import views

urlpatterns = [
    path("account/2fa/setup/", views.twofactor_setup, name="twofactor_setup"),
    path("account/2fa/verify/", views.twofactor_verify, name="twofactor_verify"),
    path("settings/general/", views.settings_general, name="settings_general"),
    path("settings/users/", views.staff_users, name="staff_users"),
]
