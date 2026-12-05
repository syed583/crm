from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("settings/groups/", views.group_mapping, name="group_mapping"),
    path("settings/leverage/", views.leverage_settings, name="leverage_settings"),
    path("settings/products/", views.product_settings, name="product_settings"),
    path("settings/import/", views.run_import, name="run_import"),
    path("login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
]
