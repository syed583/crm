from django.contrib import admin
from django.urls import include, path



def _owner_only(request) -> bool:
    """Django's own admin site opens for the Owner only: any other staff login would otherwise see it (and it is outside the CRM's per-page limits)."""
    from core.models import ROLE_OWNER, has_role
    return bool(request.user.is_active and request.user.is_staff and has_role(request.user, ROLE_OWNER))


admin.site.has_permission = _owner_only

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("portal.urls")),
    path("", include("clients.urls")),
    path("", include("core.urls")),
    path("", include("sales.urls")),
    path("", include("support.urls")),
    path("", include("promotions.urls")),
    path("", include("ib.urls")),
    path("", include("trading.urls")),
]
