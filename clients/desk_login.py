"""The settlement desk's own login page. It lets in the desk's login only; the same wrong-password limits and two-factor step as the CRM."""

from __future__ import annotations

from django.contrib.auth import views as auth_views
from django.core.exceptions import ValidationError
from django.urls import reverse, reverse_lazy

from core.auth_forms import LoginForm
from core.models import can_settle


class DeskLoginForm(LoginForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not can_settle(user):
            raise ValidationError("Wrong username or password.", code="not_desk")


class DeskLoginView(auth_views.LoginView):
    template_name = "desk/login.html"
    authentication_form = DeskLoginForm

    def get_success_url(self):
        wanted = self.get_redirect_url()
        return wanted if wanted.startswith("/settlement/") else reverse("settlement")


class DeskLogoutView(auth_views.LogoutView):
    next_page = reverse_lazy("settlement_login")
