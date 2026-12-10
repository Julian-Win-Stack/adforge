from django.urls import path

from . import api

urlpatterns = [
    path("sign-in/", api.SignIn.as_view()),
    path("sign-out/", api.SignOut.as_view()),
    path("me/", api.Me.as_view()),
    path("check/", api.Check.as_view()),
    path("invites/", api.Invites.as_view()),
    path("sign-up-link/", api.SignUpLinkView.as_view()),
    path("invites/<str:token>/", api.InviteByToken.as_view()),
]
