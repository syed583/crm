from django.urls import path

from . import views

urlpatterns = [
    path("client/offers/", views.offers, name="client_offers"),
    path("client/offers/<int:pk>/claim/", views.claim_award, name="client_claim_offer"),
    path("settings/offers/", views.rules_settings, name="offer_rules"),
    path("settings/home-boxes/", views.cards_settings, name="promo_cards"),
    path("offers/awards/", views.awards_list, name="offer_awards"),
]
