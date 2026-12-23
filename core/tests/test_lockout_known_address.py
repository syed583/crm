from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from clients.models import AuditLog
from core import lockout
from core.models import LoginAttempt


class KnownAddressTests(TestCase):
    """A stranger who types wrong passwords for someone's email must not keep that person out of their own account."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("owner1", password="right-pass-123", email="o1@example.com", is_staff=True)
        self.who = f"u:{self.user.pk}"
        for i in range(lockout.PER_ACCOUNT):                    # twenty wrong tries from twenty other addresses
            LoginAttempt.objects.create(kind="login", who=self.who, address=f"203.0.113.{i + 1}")

    def test_a_stranger_flood_locks_a_new_address_but_not_an_address_the_person_has_used(self):
        self.assertTrue(lockout.login_locked("o1@example.com", "198.51.100.7"))             # a new address is held
        AuditLog.objects.create(action="staff_login", actor=self.user, ip="198.51.100.7")
        self.assertFalse(lockout.login_locked("o1@example.com", "198.51.100.7"))            # their own address is not

    def test_an_old_sign_in_does_not_make_an_address_known(self):
        row = AuditLog.objects.create(action="staff_login", actor=self.user, ip="198.51.100.8")
        AuditLog.objects.filter(pk=row.pk).update(at=timezone.now() - timedelta(days=lockout.KNOWN_ADDRESS_DAYS + 5))
        self.assertTrue(lockout.login_locked("o1@example.com", "198.51.100.8"))

    def test_the_limit_per_account_and_address_still_holds_on_a_known_address(self):
        AuditLog.objects.create(action="staff_login", actor=self.user, ip="198.51.100.9")
        for _ in range(lockout.PER_ACCOUNT_AND_ADDRESS):
            LoginAttempt.objects.create(kind="login", who=self.who, address="198.51.100.9")
        self.assertTrue(lockout.login_locked("o1@example.com", "198.51.100.9"))
