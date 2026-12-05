"""python manage.py bootstrap_dev

Seeds the launch leverage options (1:100, 1:200, 1:500) and the four product
tiers, and creates an admin user from CRM_ADMIN_USER / CRM_ADMIN_PASSWORD in
the environment (or .env) if that user does not exist. Safe to run repeatedly.
"""

import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from mt5.models import LeverageOption, ProductTier


class Command(BaseCommand):
    help = "Seed leverage options, product tiers and a dev admin user (from env)."

    def handle(self, *args, **opts):
        for i, v in enumerate((100, 200, 500)):
            LeverageOption.objects.get_or_create(value=v, defaults={"sort_order": i})
        for i, name in enumerate(("Silver", "Gold", "Platinum", "Diamond")):
            ProductTier.objects.get_or_create(name=name, defaults={"sort_order": i})
        self.stdout.write("Leverage options and product tiers seeded.")

        user = os.environ.get("CRM_ADMIN_USER", "admin")
        password = os.environ.get("CRM_ADMIN_PASSWORD", "")
        User = get_user_model()
        if User.objects.filter(username=user).exists():
            self.stdout.write(f"Admin user '{user}' already exists.")
        elif not password:
            self.stdout.write(self.style.WARNING(
                "No CRM_ADMIN_PASSWORD set; admin user not created. Set it in .env and rerun."))
        else:
            User.objects.create_superuser(username=user, password=password, email="")
            self.stdout.write(self.style.SUCCESS(f"Admin user '{user}' created (password from env)."))
