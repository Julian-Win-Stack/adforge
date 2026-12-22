from django.urls import path

from . import api, connections, instantly

urlpatterns = [
    path("outreach/connections/", connections.Connections.as_view()),
    path(instantly.WEBHOOK_PATH.removeprefix("/api/"), connections.InstantlyReplies.as_view()),
    path("shop-links/<str:token>/", api.ShopPage.as_view()),
    path("shop-links/<str:token>/open/", api.OpenShopLink.as_view()),
    path("shop-links/<str:token>/product/", api.ShopLinkProduct.as_view()),
    path("shop-links/<str:token>/start/", api.StartFromShopLink.as_view()),
]
