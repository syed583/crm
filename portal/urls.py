from django.contrib.auth import views as auth_views
from django.urls import path

from core.auth_forms import LimitedPasswordResetForm, LoginForm
from core.auth_views import PasswordSetView

from . import bookcheck, books, livepnl, reports, summary, views, group_views, tally, symbolmap, team_report, symbolgroups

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
    path("books/tally/", tally.tally, name="lp_tally"),
    path("reports/team/", team_report.team_report, name="team_report"),
    path("books/symbols/", symbolmap.symbol_mapping, name="symbol_mapping"),
    path("books/symbols/groups/", symbolgroups.symbol_groups, name="symbol_groups"),
    path("books/check/", bookcheck.book_check, name="book_check"),
    path("books/summary/", summary.summary, name="summary"),
    path("books/check/apply/", bookcheck.book_apply, name="book_apply"),
    path("reports/live-pnl/", livepnl.live_pnl, name="live_pnl"),
    path("reports/live-pnl.json", livepnl.live_pnl_json, name="live_pnl_json"),
    path("reports/volume/", reports.volume_by_book, name="volume_by_book"),
    path("login/", auth_views.LoginView.as_view(template_name="registration/login.html", authentication_form=LoginForm), name="login"),
    path("forgot-password/", auth_views.PasswordResetView.as_view(template_name="registration/forgot.html", form_class=LimitedPasswordResetForm,
         email_template_name="registration/reset_email.txt", subject_template_name="registration/reset_subject.txt"), name="password_reset"),
    path("forgot-password/sent/", auth_views.PasswordResetDoneView.as_view(template_name="registration/forgot_sent.html"), name="password_reset_done"),
    path("reset/<uidb64>/<token>/", PasswordSetView.as_view(), name="password_reset_confirm"),
    path("reset/done/", auth_views.PasswordResetCompleteView.as_view(template_name="registration/reset_done.html"), name="password_reset_complete"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
]
