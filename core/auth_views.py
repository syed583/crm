from django.contrib.auth import views as auth_views

from . import lockout


class PasswordSetView(auth_views.PasswordResetConfirmView):
    """Choosing the new password from the emailed link also lifts the wrong-password wait."""
    template_name = "registration/reset_new.html"

    def form_valid(self, form):
        response = super().form_valid(form)
        lockout.clear(f"u:{self.user.pk}")
        return response
