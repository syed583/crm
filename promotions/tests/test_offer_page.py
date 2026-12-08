"""The Owner adds an offer with a picture and conditions; clients see it, and mistakes are explained, not crashed on."""

import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client
from clients.tests import make_owner
from promotions.models import BonusRule

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class OfferPageTests(TestCase):
    def setUp(self):
        self.owner = make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True))
        user = get_user_model().objects.create_user("amy@x.io", password="p" * 12, email="amy@x.io", first_name="Amy")
        Client.objects.create(user=user, country="AE")
        self.amy = user

    def data(self, **extra):
        return {"name": "Thirty", "kind": "deposit", "percent": "30", "fixed_amount": "0", "min_deposit": "100", "mode": "auto", "form": "credit",
                "lots_to_release": "0", "valid_days": "0", "terms": "Hold for 30 days\nOne per family", "starts_at": "2026-01-01T09:30", "active": "on", **extra}

    def test_add_edit_show_and_delete(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("offer_new"), self.data(percent="0"))
        self.assertContains(r, "needs a bonus %")
        r = self.client.post(reverse("offer_new"), self.data(image=SimpleUploadedFile("x.png", b"<html>", content_type="image/png")))
        self.assertContains(r, "Upload a JPEG, PNG or PDF")
        self.client.post(reverse("offer_new"), self.data(image=SimpleUploadedFile("banner.png", PNG, content_type="image/png")))
        rule = BonusRule.objects.get()
        self.assertTrue(rule.image)
        page = self.client.get(reverse("offer_edit", args=[rule.pk]))
        self.assertContains(page, 'value="2026-01-01T09:30"')               # saving again keeps the date
        self.client.post(reverse("offer_new"), self.data(name="Welcome", kind="welcome", percent="", fixed_amount="25"))
        self.assertTrue(BonusRule.objects.filter(name="Welcome").exists())  # a welcome offer needs no percentage
        self.client.force_login(self.amy)
        offers = self.client.get(reverse("client_offers"))
        self.assertContains(offers, "Hold for 30 days<br>One per family")
        self.assertContains(offers, reverse("offer_image", args=[rule.pk]))
        self.assertContains(self.client.get(reverse("client_home")), reverse("offer_image", args=[rule.pk]))
        self.assertEqual(self.client.get(reverse("offer_image", args=[rule.pk])).status_code, 200)
        self.client.force_login(self.owner)
        self.client.post(reverse("offer_rules"), {"offer": rule.pk, "action": "off"})
        self.client.force_login(self.amy)
        self.assertEqual(self.client.get(reverse("offer_image", args=[rule.pk])).status_code, 404)
        self.assertNotIn("Thirty", [x.name for x in self.client.get(reverse("client_offers")).context["rules"]])
        self.assertEqual(self.client.get(reverse("offer_new")).status_code, 302)        # clients cannot add offers
        self.client.force_login(self.owner)
        self.client.post(reverse("offer_rules"), {"offer": rule.pk, "action": "delete"})
        self.assertFalse(BonusRule.objects.filter(pk=rule.pk).exists())
