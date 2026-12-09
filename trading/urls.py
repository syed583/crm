from django.urls import path

from . import views

urlpatterns = [
    path("client/competitions/", views.contests, name="client_contests"),
    path("client/competitions/<int:pk>/", views.leaderboard, name="client_leaderboard"),
    path("client/copy-trading/", views.strategies, name="client_strategies"),
    path("client/copy-trading/<int:pk>/", views.strategy_detail, name="client_strategy"),
    path("client/pamm/", views.pamm, name="client_pamm"),
    path("competitions/", views.staff_contests, name="staff_contests"),
    path("competitions/<int:pk>/", views.staff_leaderboard, name="staff_leaderboard"),
    path("settings/competitions/", views.contest_settings, name="contest_settings"),
    path("copy-trading/", views.staff_strategies, name="staff_strategies"),
    path("pamm/", views.staff_pamm, name="staff_pamm"),
    path("pamm/<int:pk>/", views.staff_pamm_fund, name="staff_pamm_fund"),
]
