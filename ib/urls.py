from django.urls import path

from . import views

urlpatterns = [
    # the partner area: its own links, separate from the client area
    path("partner/", views.partner, name="partner_home"),
    path("partner/login/", views.partner_login, name="partner_login"),
    path("partner/join/", views.partner_join, name="partner_join"),
    path("r/<str:code>/", views.referral_redirect, name="referral_link"),         # the short link a partner shares
    path("partner/password/", views.partner_password, name="partner_password"),
    path("ib/", views.ib_list, name="staff_ibs"),
    path("partner/invite/<str:token>/", views.partner_invite, name="partner_invite"),
    path("ib/tree/", views.ib_tree, name="staff_ib_tree"),
    path("ib/guide/", views.ib_guide, name="ib_guide"),
    path("ib/payouts/", views.ib_payouts, name="staff_ib_payouts"),
    path("ib/<int:pk>/", views.ib_detail, name="staff_ib_detail"),
    path("ib/<int:pk>/symbols/", views.ib_symbols, name="ib_symbols"),
    path("ib/proof/<int:pk>/", views.proof_file, name="staff_ib_proof"),
    path("settings/ib-network/", views.ib_network_settings, name="ib_network"),
    path("settings/ib-plans/", views.plans_settings, name="ib_plans"),
    path("settings/ib-rebates/", views.rebates, name="ib_rebates"),
    path("settings/ib-rebates/symbols/", views.rebate_symbols, name="ib_symbol_rebates"),
    path("settings/ib-spreads/", views.spreads_settings, name="ib_spreads"),
]
