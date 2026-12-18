"""add_brochure_offers puts the brochure's offers in as switched-off drafts, and running it again changes nothing."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from promotions.models import BonusRule, PromoCard


class BrochureOffers(TestCase):
    def run_it(self):
        out = StringIO()
        call_command("add_brochure_offers", stdout=out)
        return out.getvalue()

    def test_the_offers_are_added_switched_off_with_the_brochure_figures(self):
        text = self.run_it()
        welcome = BonusRule.objects.get(name="Welcome bonus $10")
        first = BonusRule.objects.get(name="50% bonus on first deposit")
        self.assertEqual((welcome.kind, float(welcome.fixed_amount), welcome.active), ("welcome", 10.0, False))
        self.assertEqual((first.kind, float(first.percent), first.once_per_client, first.mode, first.active), ("deposit", 50.0, True, "auto", False))
        self.assertEqual(PromoCard.objects.count(), 5)
        self.assertFalse(PromoCard.objects.filter(active=True).exists())
        self.assertEqual(PromoCard.objects.get(title="$10 welcome bonus").rule, welcome)
        self.assertIn("Nothing is live yet", text)

    def test_running_it_again_changes_nothing_and_keeps_what_the_owner_edited(self):
        self.run_it()
        rule = BonusRule.objects.get(name="50% bonus on first deposit")
        rule.min_deposit, rule.active = 100, True
        rule.save()
        again = self.run_it()
        self.assertEqual(BonusRule.objects.count(), 2)
        self.assertEqual(PromoCard.objects.count(), 5)
        rule.refresh_from_db()
        self.assertEqual((float(rule.min_deposit), rule.active), (100.0, True))
        self.assertIn("already there, not changed: bonus rule '50% bonus on first deposit' (now ON)", again)
