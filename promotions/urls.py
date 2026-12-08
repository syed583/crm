from django.urls import path

from . import views

urlpatterns = [
    path("client/offers/", views.offers, name="client_offers"),
    path("client/offers/<int:pk>/claim/", views.claim_award, name="client_claim_offer"),
    path("settings/offers/", views.rules_settings, name="offer_rules"),
    path("settings/offers/new/", views.offer_edit, name="offer_new"),
    path("settings/offers/<int:pk>/", views.offer_edit, name="offer_edit"),
    path("offers/<int:pk>/picture/", views.offer_image, name="offer_image"),
    path("settings/home-boxes/", views.cards_settings, name="promo_cards"),
    path("offers/awards/", views.awards_list, name="offer_awards"),
]
