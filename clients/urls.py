from django.urls import path

from . import views_client as c
from . import views_staff as s

urlpatterns = [
    path("after-login/", c.post_login, name="post_login"),
    path("register/", c.register, name="register"),
    path("client/", c.home, name="client_home"),
    path("client/kyc/", c.kyc, name="client_kyc"),
    path("client/accounts/new/<str:kind>/", c.open_account_view, name="client_open_account"),
    path("client/accounts/<int:pk>/created/", c.account_created, name="client_account_created"),
    path("client/accounts/<int:pk>/reset-password/", c.account_reset_password, name="client_account_reset_password"),
    path("client/accounts/<int:pk>/refresh/", c.account_refresh, name="client_account_refresh"),
    path("clients/", s.client_list, name="staff_clients"),
    path("clients/kyc-queue/", s.kyc_queue, name="staff_kyc_queue"),
    path("clients/<int:pk>/", s.client_detail, name="staff_client_detail"),
    path("clients/documents/<int:pk>/", s.document_download, name="staff_document"),
]
