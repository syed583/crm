"""python manage.py create_settlement_login [--username NAME] [--reset-2fa]

Makes (or gives a new password to) the one login of the settlement desk at /settlement/. You type the password here, on the server: it is not
shown, not written anywhere and never part of the code. Run it in your own PowerShell window.
"""

from __future__ import annotations

import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from clients.models import log
from core import lockout
from core.models import ROLE_SETTLEMENT, TwoFactor, ensure_roles

USERNAME = "STGmarketowner"


class Command(BaseCommand):
    help = "Make the settlement desk's login, or give it a new password."

    def add_arguments(self, parser):
        parser.add_argument("--username", default=USERNAME)
        parser.add_argument("--reset-2fa", action="store_true", help="forget the authenticator app: it is set up again at the next login")

    def handle(self, *args, **opts):
        ensure_roles()
        User = get_user_model()
        name = opts["username"].strip()
        desk = Group.objects.get(name=ROLE_SETTLEMENT)
        user = User.objects.filter(username__iexact=name).first()
        if user is not None and not user.groups.filter(pk=desk.pk).exists():
            raise CommandError(f"{user.username} is already a CRM or client login. Choose another username for the desk.")
        user = user or User(username=name)
        password = getpass.getpass(f"Password for {user.username}: ")
        if password != getpass.getpass("The same password again: "):
            raise CommandError("The two passwords are not the same. Nothing was changed.")
        try:
            validate_password(password, user)
        except ValidationError as exc:
            raise CommandError("Choose another password: " + " ".join(exc.messages))
        user.is_staff, user.is_active, user.is_superuser = True, True, False
        user.set_password(password)
        user.save()
        user.groups.set([desk])
        others = list(desk.user_set.exclude(pk=user.pk))
        for other in others:
            other.groups.remove(desk)          # there is one desk login
        if opts["reset_2fa"]:
            TwoFactor.objects.filter(user=user).delete()
        lockout.clear(f"u:{user.pk}")
        log("settlement_login_set", detail=user.username)
        self.stdout.write(f"Done. Log in at /settlement/ as {user.username}."
                          + (f" Desk access removed from: {', '.join(o.username for o in others)}." if others else ""))
