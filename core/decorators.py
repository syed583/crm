from functools import wraps

from django.contrib import messages
from django.shortcuts import redirect

from clients.decorators import staff_required

from .models import MONEY_ROLES, has_role


def role_required(*roles):
    """Staff with at least one of the roles (superusers always pass)."""
    def deco(view):
        @staff_required
        @wraps(view)
        def inner(request, *args, **kwargs):
            if not has_role(request.user, *roles):
                messages.error(request, "Your role does not allow that page.")
                return redirect("dashboard")
            return view(request, *args, **kwargs)
        return inner
    return deco


money_role_required = role_required(*MONEY_ROLES)
