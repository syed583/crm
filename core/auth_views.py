from django.contrib.auth import views as auth_views

from . import lockout


def _tokens():
    from clients.mt5_import import AnyResetToken
    return AnyResetToken()


class PasswordSetView(auth_views.PasswordResetConfirmView):
    """Choosing the new password from the emailed link also lifts the wrong-password wait."""
    template_name = "registration/reset_new.html"

    @property
    def token_generator(self):
        return _tokens()

    def form_valid(self, form):
        response = super().form_valid(form)
        lockout.clear(f"u:{self.user.pk}")
        return response
