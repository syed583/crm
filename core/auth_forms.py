"""Login and password-reset forms with the try limits."""

from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm
from django.core.exceptions import ValidationError
from datetime import timedelta

from . import lockout


class LoginForm(AuthenticationForm):
    def clean(self):
        name = self.cleaned_data.get("username")
        if name and lockout.login_locked(name, lockout.address_of(self.request)):
            raise ValidationError(lockout.LOCKED_MESSAGE, code="locked")
        return super().clean()


class LimitedPasswordResetForm(PasswordResetForm):
    """At most 3 reset emails an hour for one address and 10 from one computer. The page answers the same either way."""

    def save(self, *args, **kwargs):
        request = kwargs.get("request")
        who, address, hour = self.cleaned_data["email"].strip().lower(), lockout.address_of(request), timedelta(hours=1)
        if lockout.count("reset", who=who, window=hour) >= 3 or lockout.count("reset", address=address, window=hour) >= 10:
            return
        lockout.record("reset", who, address)
        super().save(*args, **kwargs)
