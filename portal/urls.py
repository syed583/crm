from django.contrib.auth import views as auth_views
from django.urls import path

from core.auth_forms import LimitedPasswordResetForm, LoginForm
from core.auth_views import PasswordSetView

from . import auto_accounts, bridge, group_views, livepnl, lp, tradecosts, managers_report, reports, summary, symbolgroups, team_report, views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("settings/groups/", views.group_mapping, name="group_mapping"),
    path("settings/groups/<int:pk>/", views.group_detail, name="group_detail"),
    path("settings/auto-accounts/", auto_accounts.auto_accounts, name="auto_accounts"),
    path("settings/leverage/", views.leverage_settings, name="leverage_settings"),
    path("settings/products/", views.product_settings, name="product_settings"),
    path("settings/import/", views.run_import, name="run_import"),
    path("settings/mt5-groups/", group_views.group_list, name="mt5_groups"),
    path("settings/mt5-groups/<int:pk>/", group_views.group_edit, name="mt5_group_edit"),
    path("mt5/move/<int:login>/", group_views.account_move, name="mt5_account_move"),
    path("reports/", reports.reports, name="reports"),
    path("reports/sales/", reports.reports_sales, name="reports_sales"),
    path("reports/money/", reports.reports_money, name="reports_money"),
    path("reports/daily/", reports.reports_daily, name="reports_daily"),
    path("reports/accounts/", reports.client_accounts, name="client_accounts"),
    path("reports/managers/", managers_report.managers_report, name="reports_managers"),
    path("reports/money.csv", reports.money_csv, name="money_csv"),
    path("reports/team/", team_report.team_report, name="team_report"),
    path("books/symbols/groups/", symbolgroups.symbol_groups, name="symbol_groups"),
    path("books/summary/", summary.summary, name="summary"),
    path("reports/live-pnl/", livepnl.live_pnl, name="live_pnl"),
    path("reports/live-pnl.json", livepnl.live_pnl_json, name="live_pnl_json"),
    path("clients/trading-now/", livepnl.trading_now, name="trading_now"),
    path("clients/trading-now.json", livepnl.trading_now_json, name="trading_now_json"),
    path("clients/trading-now/toggle/", livepnl.trading_now_toggle, name="trading_now_toggle"),
    path("reports/trade-costs/", tradecosts.trade_costs, name="trade_costs"),
    path("reports/bridge/", bridge.bridge_status, name="bridge_status"),
    path("reports/lp/", lp.lp_eod, name="lp_eod"),
    path("reports/lp/statement/", lp.lp_statement_page, name="lp_statement"),
    path("reports/lp/abook/history/", lp.lp_abook_history, name="lp_abook_history"),
    path("reports/lp/abook/check/", lp.lp_abook_check, name="lp_abook_check"),
    path("reports/lp/abook/", lp.lp_abook, name="lp_abook"),
    path("login/", auth_views.LoginView.as_view(template_name="registration/login.html", authentication_form=LoginForm), name="login"),
    path("forgot-password/", auth_views.PasswordResetView.as_view(template_name="registration/forgot.html", form_class=LimitedPasswordResetForm,
         email_template_name="registration/reset_email.txt", subject_template_name="registration/reset_subject.txt"), name="password_reset"),
    path("forgot-password/sent/", auth_views.PasswordResetDoneView.as_view(template_name="registration/forgot_sent.html"), name="password_reset_done"),
    path("reset/<uidb64>/<token>/", PasswordSetView.as_view(), name="password_reset_confirm"),
    path("reset/done/", auth_views.PasswordResetCompleteView.as_view(template_name="registration/reset_done.html"), name="password_reset_complete"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
]
