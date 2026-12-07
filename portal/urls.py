from django.contrib.auth import views as auth_views
from django.urls import path

from . import bookcheck, books, livepnl, reports, summary, views, group_views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("settings/groups/", views.group_mapping, name="group_mapping"),
    path("settings/leverage/", views.leverage_settings, name="leverage_settings"),
    path("settings/products/", views.product_settings, name="product_settings"),
    path("settings/import/", views.run_import, name="run_import"),
    path("settings/mt5-groups/", group_views.group_list, name="mt5_groups"),
    path("settings/mt5-groups/<int:pk>/", group_views.group_edit, name="mt5_group_edit"),
    path("mt5/move/<int:login>/", group_views.account_move, name="mt5_account_move"),
    path("reports/", reports.reports, name="reports"),
    path("reports/accounts/", reports.client_accounts, name="client_accounts"),
    path("reports/money.csv", reports.money_csv, name="money_csv"),
    path("books/live/", books.books_live, name="books_live"),
    path("books/check/", bookcheck.book_check, name="book_check"),
    path("books/summary/", summary.summary, name="summary"),
    path("books/check/apply/", bookcheck.book_apply, name="book_apply"),
    path("reports/live-pnl/", livepnl.live_pnl, name="live_pnl"),
    path("reports/live-pnl.json", livepnl.live_pnl_json, name="live_pnl_json"),
    path("reports/volume/", reports.volume_by_book, name="volume_by_book"),
    path("login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
]
