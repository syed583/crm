from django.urls import path

from . import views, waiting

urlpatterns = [
    path("support/staff/waiting.json", waiting.waiting_json, name="support_waiting"),
    path("support/", views.client_tickets, name="client_tickets"),
    path("support/tickets/<int:pk>/", views.client_ticket, name="client_ticket"),
    path("support/tickets/<int:pk>/messages.json", views.client_messages_json, name="client_ticket_messages"),
    path("support/staff/", views.staff_tickets, name="staff_tickets"),
    path("support/staff/complaints/", views.complaint_register, name="complaint_register"),
    path("support/staff/tickets/<int:pk>/", views.staff_ticket, name="staff_ticket"),
    path("support/staff/tickets/<int:pk>/messages.json", views.staff_messages_json, name="staff_ticket_messages"),
]
