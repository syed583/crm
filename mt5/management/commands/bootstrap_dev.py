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
        from core.models import ROLE_OWNER, ensure_roles
        from django.contrib.auth.models import Group
        from sales.models import MessageTemplate, Stage
        ensure_roles()
        Stage.seed()
        MessageTemplate.objects.get_or_create(channel="email", name="Welcome", defaults={
            "subject": "Welcome to {company}", "approved": True,
            "body": "Hi {first_name},\n\nThanks for registering with {company}. I am {agent}, your account manager. Reply to this email or message me any time.\n\nBest regards,\n{agent}"})
        MessageTemplate.objects.get_or_create(channel="whatsapp", name="Intro", defaults={
            "body": "Hi {first_name}, this is {agent} from {company}. Is now a good time for a quick call about your trading account?"})
        self.stdout.write("Roles, pipeline stages and templates seeded.")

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
        u = User.objects.filter(username=user).first()
        if u:
            u.groups.add(Group.objects.get(name=ROLE_OWNER))
