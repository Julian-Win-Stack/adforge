from django.urls import path

from . import api, instantly

urlpatterns = [
    path("connections/", api.Connections.as_view()),
    path(instantly.WEBHOOK_PATH.removeprefix("/api/outreach/"), api.InstantlyReplies.as_view()),
]
