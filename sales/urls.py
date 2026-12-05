from django.urls import path

from . import views

urlpatterns = [
    path("leads/", views.leads, name="leads"),
    path("leads/kanban/", views.kanban, name="kanban"),
    path("leads/new/", views.lead_new, name="lead_new"),
    path("leads/import/", views.lead_import, name="lead_import"),
    path("leads/<int:pk>/", views.lead_detail, name="lead_detail"),
    path("leads/<int:pk>/move/", views.lead_move, name="lead_move"),
    path("api/leads/", views.lead_capture_api, name="lead_capture_api"),
    path("tasks/", views.tasks, name="tasks"),
    path("tasks/<int:pk>/done/", views.task_done, name="task_done"),
    path("clients/<int:pk>/activity/", views.client_activity, name="client_activity"),
    path("settings/pipeline/", views.pipeline_settings, name="pipeline_settings"),
    path("settings/templates/", views.templates_settings, name="templates_settings"),
    path("settings/scoring/", views.scoring_settings, name="scoring_settings"),
    path("settings/assignment/", views.assignment_settings, name="assignment_settings"),
]
