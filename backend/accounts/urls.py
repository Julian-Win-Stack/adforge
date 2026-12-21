from django.urls import path

from . import api

urlpatterns = [
    path("sign-in/", api.SignIn.as_view()),
    path("sign-out/", api.SignOut.as_view()),
    path("me/", api.Me.as_view()),
    path("check/", api.Check.as_view()),
    path("invites/", api.Invites.as_view()),
    path("sign-up-link/", api.SignUpLinkView.as_view()),
    path("one-person-links/", api.OnePersonLinks.as_view()),
    path("invites/<str:token>/", api.InviteByToken.as_view()),
    path("confirm/resend/", api.ResendConfirm.as_view()),
    path("confirm/<str:token>/", api.ConfirmEmail.as_view()),
    path("password-reset/", api.PasswordReset.as_view()),
    path("password-reset/<str:uid>/<str:token>/", api.PasswordResetByLink.as_view()),
    path("more-ads/", api.MoreAds.as_view()),
    path("people/", api.People.as_view()),
    path("people/<int:pk>/free-ads/", api.ChangeFreeAds.as_view()),
    path("people/<int:pk>/remove-card/", api.RemoveCard.as_view()),
    path("people/cards/", api.CardTotals.as_view()),
    path("people/waiting/", api.WaitingCards.as_view()),
    path("people/waiting/remove/", api.RemoveWaitingCard.as_view()),
    path("people/charge/", api.ChargeTheCards.as_view()),
    path("card/", api.CardPage.as_view()),
    path("card/check/", api.CardCheck.as_view()),
    path("pay/", api.PayPage.as_view()),
    path("pay-link/", api.PayLink.as_view()),
    path("pay-link/done/<str:token>/", api.PayLinkDone.as_view()),
    path("stripe-webhook/", api.StripeWebhook.as_view()),
    path("offer/", api.Offer.as_view()),
    path("terms/", api.Terms.as_view()),
]
