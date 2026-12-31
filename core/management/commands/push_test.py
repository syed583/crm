"""Sends a test "calling" notification to one client's devices and says what the push service answered.

    manage.py push_test <client id>

Shows, per device, which service it is (Apple / Google / Mozilla / Microsoft) and whether it accepted the message. Nothing secret is printed.
"""

from urllib.parse import urlparse

from django.core.management.base import BaseCommand, CommandError

from clients.models import Client
from core import push
from core.models import PushSubscription


class Command(BaseCommand):
    help = "Send a test call notification to one client and show the result per device."

    def add_arguments(self, parser):
        parser.add_argument("client_id", type=int)

    def handle(self, *args, **opts):
        client = Client.objects.select_related("user").filter(pk=opts["client_id"]).first()
        if client is None:
            raise CommandError("No client with that id.")
        if not push.push_enabled():
            raise CommandError("Notifications are not set up on this server (keys or pywebpush missing).")
        subs = list(PushSubscription.objects.filter(user=client.user))
        self.stdout.write(f"Devices with notifications on: {len(subs)}")
        for sub in subs:
            host = urlparse(sub.endpoint).netloc
            ok, code, why = push._send_one(sub, push._payload("TEST"))
            self.stdout.write(f"  {host}: {'accepted' if ok else 'REFUSED'} (status {code}) {why}".rstrip())
        if not subs:
            self.stdout.write("  The client has not turned on call notifications on any device.")
