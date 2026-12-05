from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect


def staff_required(view):
    @login_required
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not request.user.is_staff:
            return redirect("client_home")
        return view(request, *args, **kwargs)
    return inner


def client_required(view):
    """The logged-in user must have a Client profile. Staff are sent to their dashboard."""
    @login_required
    @wraps(view)
    def inner(request, *args, **kwargs):
        client = getattr(request.user, "client", None)
        if client is None:
            if request.user.is_staff:
                return redirect("dashboard")
            raise PermissionDenied("This login has no client profile.")
        request.client = client
        return view(request, *args, **kwargs)
    return inner
