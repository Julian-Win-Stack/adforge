from django.urls import path

from . import api, connections, instantly, to_send_api

urlpatterns = [
    path("outreach/connections/", connections.Connections.as_view()),
    path("outreach/gmail/", connections.GmailAccounts.as_view()),
    path("outreach/gmail/<int:mailbox_id>/", connections.GmailAccount.as_view()),
    path(instantly.WEBHOOK_PATH.removeprefix("/api/"), connections.InstantlyReplies.as_view()),
    path("shop-links/<str:token>/", api.ShopPage.as_view()),
    path("shop-links/<str:token>/open/", api.OpenShopLink.as_view()),
    path("shop-links/<str:token>/product/", api.ShopLinkProduct.as_view()),
    path("shop-links/<str:token>/start/", api.StartFromShopLink.as_view()),
    path("outreach/writing/", api.Writing.as_view()),
    path("outreach/to-send/", to_send_api.ToSend.as_view()),
    path("outreach/summary/", to_send_api.Summary.as_view()),
    path("outreach/drafts/<int:draft_id>/", to_send_api.DraftText.as_view()),
    path("outreach/drafts/<int:draft_id>/notes/", to_send_api.DraftNotes.as_view()),
    path("outreach/drafts/<int:draft_id>/notes/<int:note_id>/", to_send_api.DraftNote.as_view()),
    path("outreach/drafts/<int:draft_id>/<str:button>/", to_send_api.DraftButton.as_view()),
    path("outreach/threads/<int:thread_id>/ask/", to_send_api.AskForEmail.as_view()),
    path("outreach/threads/<int:thread_id>/pick/", to_send_api.PickChats.as_view()),
    path("outreach/threads/<int:thread_id>/unskip/", to_send_api.UnskipPick.as_view()),
    path(
        "outreach/wrong-links/<int:wrong_id>/<str:button>/", to_send_api.WrongLinkButton.as_view()
    ),
    path("outreach/shops/", to_send_api.ShopChoices.as_view()),
    path("outreach/chats/<uuid:session_id>/", to_send_api.ChatShop.as_view()),
    path("outreach/automatic-reply/", api.AutomaticReply.as_view()),
    path("outreach/automatic-follow-ups/", api.AutomaticFollowUps.as_view()),
    path("outreach/ad-by-itself/", api.AdByItself.as_view()),
    path("outreach/messages/<int:message_id>/pile/", api.MessagePile.as_view()),
]
