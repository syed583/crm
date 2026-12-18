"""manage.py add_brochure_offers: put the offers of the STG Markets brochure (page 3) into the CRM as DRAFTS.

    manage.py add_brochure_offers

Creates the two bonus rules and the boxes for the client home page, all switched OFF. Nothing is shown to clients and no bonus is paid until the Owner opens
Settings > Bonuses & offers, checks the terms (the brochure gives no minimum deposit, lots to release or expiry) and ticks Active. Safe to run again: an
offer that is already there (same name) is left exactly as it is. Reads and writes only these offer tables; no MT5, no money moves.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand

from promotions.models import BonusRule, PromoCard

RULES = [
    dict(name="Welcome bonus $10", kind=BonusRule.Kind.WELCOME, fixed_amount=Decimal("10"),
         description="Register with us and get a $10 welcome bonus.", terms="One welcome bonus for each client.\nGiven on your first real account once your identity is approved."),
    dict(name="50% bonus on first deposit", kind=BonusRule.Kind.DEPOSIT, percent=Decimal("50"), mode=BonusRule.Mode.AUTO, once_per_client=True,
         description="Get a 50% bonus on your first deposit.", terms="One 50% bonus for each client, on the first deposit.\nGiven automatically on a completed deposit to a real account."),
]
CARDS = [
    dict(title="$10 welcome bonus", text="Register here and get a $10 welcome bonus.", badge="$10 BONUS", button_text="Register now", button_link="/client/offers/", rule="Welcome bonus $10", sort_order=10, kind=PromoCard.Kind.OFFER),
    dict(title="50% bonus on your first deposit", text="Deposit for the first time and we add 50% on top.", badge="50% BONUS", button_text="Deposit now", button_link="/client/money/", rule="50% bonus on first deposit", sort_order=20, kind=PromoCard.Kind.OFFER),
    dict(title="Win $1,000", text="Show your excellence. Join the competition and win $1,000.", badge="CHALLENGE", button_text="See the competition", button_link="/client/competitions/", sort_order=30, kind=PromoCard.Kind.OFFER),
    dict(title="Copy trade", text="Copy expert traders automatically. Now available at STG Markets.", badge="NEW", button_text="Copy a trader", button_link="/client/copy-trading/", sort_order=40, kind=PromoCard.Kind.PRODUCT),
    dict(title="Leverage up to 1:500", text="Trade with leverage up to 1:500.", badge="1:500", button_text="Open an account", button_link="/client/money/", sort_order=50, kind=PromoCard.Kind.PRODUCT),
]


class Command(BaseCommand):
    help = "Add the brochure's offers as switched-off drafts."

    def handle(self, *args, **opts):
        w = self.stdout.write
        rules = {}
        for spec in RULES:
            rule, made = BonusRule.objects.get_or_create(name=spec["name"], defaults={**{k: v for k, v in spec.items() if k != "name"}, "active": False})
            rules[rule.name] = rule
            w(f"{'added (OFF)' if made else 'already there, not changed'}: bonus rule '{rule.name}' (now {'ON' if rule.active else 'OFF'})")
        for spec in CARDS:
            fields = {k: v for k, v in spec.items() if k not in ("title", "rule")}
            card, made = PromoCard.objects.get_or_create(title=spec["title"], defaults={**fields, "rule": rules.get(spec.get("rule", "")), "active": False})
            w(f"{'added (OFF)' if made else 'already there, not changed'}: home page box '{card.title}' (now {'ON' if card.active else 'OFF'})")
        w("")
        w("Nothing is live yet. Open Settings > Bonuses & offers, check the terms, then tick Active on each offer and box you want clients to see.")
        w("Not added (the CRM has no such feature or it is set elsewhere): $1 rebate after 300 lots a month, 1% lifetime referral commission, 70% spread rebate and $10 per account for partners (IB plans), swap-free account, 10-minute withdrawal.")
