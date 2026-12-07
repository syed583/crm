from django.urls import path

from . import views

urlpatterns = [
    path("client/partner/", views.partner, name="client_partner"),
    path("ib/", views.ib_list, name="staff_ibs"),
    path("ib/<int:pk>/", views.ib_detail, name="staff_ib_detail"),
    path("ib/proof/<int:pk>/", views.proof_file, name="staff_ib_proof"),
    path("settings/ib-plans/", views.plans_settings, name="ib_plans"),
    path("settings/ib-spreads/", views.spreads_settings, name="ib_spreads"),
]
