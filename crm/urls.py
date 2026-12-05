from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("portal.urls")),
    path("", include("clients.urls")),
    path("", include("core.urls")),
    path("", include("sales.urls")),
    path("", include("support.urls")),
]
