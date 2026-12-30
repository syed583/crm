from django.urls import path

from . import views, legal, telegram_views, health, gateway_check, calls

urlpatterns = [
    path("healthz/", health.healthz, name="healthz"),
    path("account/2fa/setup/", views.twofactor_setup, name="twofactor_setup"),
    path("account/2fa/verify/", views.twofactor_verify, name="twofactor_verify"),
    path("settings/general/", views.settings_general, name="settings_general"),
    path("settings/legal/", legal.edit, name="legal_edit"),
    path("settings/usd-inr-rate/", views.usd_inr_rate_page, name="usd_inr_rate"),
    path("settings/gateways/", views.gateways_page, name="gateways"),
    path("settings/gateways/check-rameepay/", gateway_check.check_rameepay, name="gateway_check_rameepay"),
    path("settings/sumsub/", views.sumsub_page, name="sumsub_settings"),
    path("settings/email-templates/", views.email_templates, name="email_templates"),
    path("settings/email-templates/<int:pk>/", views.email_template_edit, name="email_template_edit"),
    path("legal/<slug:slug>/", legal.page, name="legal_page"),
    path("notifications/", views.notifications_page, name="notifications"),
    path("client/notifications/", views.client_notifications, name="client_notifications"),
    path("notifications/count.json", views.notifications_count, name="notifications_count"),
    path("telegram/", telegram_views.telegram_page, name="telegram_page"),
    path("telegram/status/", telegram_views.telegram_status, name="telegram_status"),
    path("settings/logins/", views.login_history, name="login_history"),
    path("settings/login-countries/", views.login_countries, name="login_countries"),
    path("settings/countries/", views.country_access, name="country_access"),
    path("settings/users/", views.staff_users, name="staff_users"),
    path("calls/panel/<int:client_id>/", calls.call_panel, name="call_panel"),
    path("calls/start.json", calls.call_start, name="call_start"),
    path("calls/log.json", calls.call_log, name="call_log"),
    path("settings/calls/", calls.call_settings, name="call_settings"),
]
