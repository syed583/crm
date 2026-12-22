from django.urls import path

from django.views.generic import RedirectView

from . import rule_views, views

urlpatterns = [
    # the partner area: its own links, separate from the client area
    path("partner/", views.partner, name="partner_home"),
    path("partner/login/", views.partner_login, name="partner_login"),
    path("partner/join/", views.partner_join, name="partner_join"),
    path("r/<str:code>/", views.referral_redirect, name="referral_link"),
    path("i/<str:code>/", views.ib_join_redirect, name="ib_join_link"),               # the IB link: a person who signs up with it becomes a sub-IB of that partner         # the short link a partner shares
    path("partner/password/", views.partner_password, name="partner_password"),
    path("ib/", views.ib_list, name="staff_ibs"),
    path("partner/invite/<str:token>/", views.partner_invite, name="partner_invite"),
    path("ib/tree/", views.ib_tree, name="staff_ib_tree"),
    path("ib/guide/", views.ib_guide, name="ib_guide"),
    path("ib/payouts/", views.ib_payouts, name="staff_ib_payouts"),
    path("ib/<int:pk>/", views.ib_detail, name="staff_ib_detail"),
    path("ib/<int:pk>/assign/", views.ib_assign, name="staff_ib_assign"),
    path("ib/proof/<int:pk>/", views.proof_file, name="staff_ib_proof"),
    path("settings/ib-network/", views.ib_network_settings, name="ib_network"),
    path("settings/ib-plans/", rule_views.rules_list, name="ib_plans"),
    path("settings/ib-plans/<int:pk>/", rule_views.rule_detail, name="ib_rule"),
    path("settings/ib-symbol-groups/", rule_views.symbol_groups, name="ib_symbol_groups"),
    path("settings/ib-symbol-groups/symbols.json", rule_views.symbol_list_json, name="ib_symbol_list"),
    path("settings/ib-symbol-groups/<int:pk>/", rule_views.symbol_group, name="ib_symbol_group"),
    path("settings/ib-rebates/", RedirectView.as_view(pattern_name="ib_plans", permanent=False), name="ib_rebates"),
    path("settings/ib-spreads/", views.spreads_settings, name="ib_spreads"),
]
