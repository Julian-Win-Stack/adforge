from django.urls import path

from . import api

urlpatterns = [
    path("seen/", api.Seen.as_view()),
    path("shared/<str:token>/seen/", api.SharedSeen.as_view()),
]
