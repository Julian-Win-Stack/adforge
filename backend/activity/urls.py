from django.urls import path

from . import api, health

urlpatterns = [
    path("health/", health.health),
    path("touch/", api.Touched.as_view()),
    path("seen/", api.Seen.as_view()),
    path("seen/screen/", api.ScreenSeen.as_view()),
    path("door/seen/", api.DoorSeen.as_view()),
    path("pay/seen/", api.PaySeen.as_view()),
    path("shared/<str:token>/seen/", api.SharedSeen.as_view()),
    path("shared/<str:token>/answer/", api.SharedQuestion.as_view()),
    path("shared/<str:token>/card/", api.SharedCardPage.as_view()),
    path("sessions/<uuid:session_id>/emailed-video/", api.EmailedVideo.as_view()),
    path("sessions/<uuid:session_id>/post-question/", api.PostQuestion.as_view()),
    path("sessions/<uuid:session_id>/fix-pointer/", api.FixPointer.as_view()),
    path("activity/", api.Everyone.as_view()),
    path("activity/links/", api.Links.as_view()),
    path("activity/in-the-app/", api.InTheApp.as_view()),
    path("activity/shops/", api.Shops.as_view()),
    path("activity/shops/days/", api.SentDays.as_view()),
    path("activity/shops/one/", api.OneShop.as_view()),
    path("activity/chats/", api.ShopChats.as_view()),
    path("activity/chats/<uuid:session_id>/", api.ShopChat.as_view()),
    path("activity/accounts/<int:user_id>/own/", api.OwnAccount.as_view()),
    path("activity/<int:user_id>/", api.PersonTimeline.as_view()),
    path("activity/<int:user_id>/recordings/<str:page>/", api.Recording.as_view()),
    path("activity/<int:user_id>/recordings/<str:page>/<int:number>/", api.RecordingPart.as_view()),
    path("activity/rows/<int:row_id>/mine/", api.Mine.as_view()),
]
