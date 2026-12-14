from django.urls import path

from . import views_client as c
from . import balancesheet, booksheet, desk, documents, onboarding, payments, settlement, statement_views
from . import views_mt5check as m
from . import views_staff as s
from . import views_sumsub

urlpatterns = [
    path("after-login/", c.post_login, name="post_login"),
    path("accept-terms/", c.accept_terms, name="accept_terms"),
    path("register/", c.register, name="register"),
    path("client/", c.home, name="client_home"),
    path("client/kyc/", c.kyc, name="client_kyc"),
    path("client/accounts/new/<str:kind>/", c.open_account_view, name="client_open_account"),
    path("client/accounts/<int:pk>/created/", c.account_created, name="client_account_created"),
    path("client/accounts/<int:pk>/reset-password/", c.account_reset_password, name="client_account_reset_password"),
    path("client/accounts/<int:pk>/refresh/", c.account_refresh, name="client_account_refresh"),
    path("client/accounts/<int:pk>/", c.account_detail, name="client_account_detail"),
    path("client/money/", c.money, name="client_money"),
    path("client/accounts/live.json", c.accounts_live_json, name="client_accounts_live"),
    path("client/summary/", c.my_summary, name="client_summary"),
    path("client/profile/", c.profile, name="client_profile"),
    path("client/terminal/", c.web_terminal, name="client_terminal"),
    path("client/wallet/", c.wallet_page, name="client_wallet"),
    path("wallets/", s.wallets, name="staff_wallets"),
    path("client/documents/", documents.my_documents, name="client_documents"),
    path("documents/<int:pk>/", documents.download, name="file_download"),
    path("clients/<int:pk>/files/", documents.client_files, name="staff_client_files"),
    path("settings/documents/", documents.company_files, name="company_files"),
    path("client/application/", onboarding.my_application, name="client_application"),
    path("clients/new/", onboarding.new_client, name="staff_new_client"),
    path("clients/<int:pk>/application/", onboarding.client_application_staff, name="staff_client_application"),
    path("mt5/account/<int:login>/", desk.account_desk, name="account_desk"),
    path("settlement/", settlement.settlement, name="settlement"),
    path("settlement/book-sheet/", balancesheet.balance_sheet, name="book_sheet"),
    path("settlement/pl-sheet/", booksheet.pl_sheet, name="pl_sheet"),
    path("settlement/pl-sheet/<int:pk>/", booksheet.saved_sheet, name="pl_sheet_saved"),
    path("api/payments/notify/", payments.gateway_notify, name="gateway_notify"),
    path("api/sumsub/webhook/", views_sumsub.webhook, name="sumsub_webhook"),
    path("client/kyc/face-check/", views_sumsub.face_check, name="client_sumsub_face_check"),
    path("settings/statements/", statement_views.statement_settings, name="statement_settings"),
    path("account/password/", __import__("django.contrib.auth.views", fromlist=["PasswordChangeView"]).PasswordChangeView.as_view(
        template_name="registration/password_change.html", success_url="/after-login/"), name="password_change"),
    path("transactions/", s.transactions, name="staff_transactions"),
    path("transactions/<int:pk>/review/", s.transaction_review, name="staff_transaction_review"),
    path("clients/<int:pk>/post-transaction/", s.staff_post, name="staff_post_transaction"),
    path("accounts/<int:pk>/", s.staff_account_detail, name="staff_account_detail"),
    path("mt5/check/", m.mt5_check, name="staff_mt5_check"),
    path("mt5/reconcile/", m.mt5_reconcile, name="staff_mt5_reconcile"),
    path("mt5/attach/", m.mt5_attach, name="staff_mt5_attach"),
    path("clients/", s.client_list, name="staff_clients"),
    path("search/", s.staff_search, name="staff_search"),
    path("clients/mt5/", s.mt5_users, name="staff_mt5_users"),
    path("clients/mt5/import/", m.mt5_import, name="staff_mt5_import"),
    path("clients/kyc-queue/", s.kyc_queue, name="staff_kyc_queue"),
    path("clients/<int:pk>/", s.client_detail, name="staff_client_detail"),
    path("clients/documents/<int:pk>/", s.document_download, name="staff_document"),
]
