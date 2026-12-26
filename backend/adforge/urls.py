from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from accounts.founder_video import public_file
from chat.sharing import shared_file

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/", include("accounts.urls")),
    path("api/", include("chat.urls")),
    path("api/", include("jobs.urls")),
    path("api/", include("bench.urls")),
    path("api/", include("activity.urls")),
    path("api/", include("outreach.urls")),
    # A shared video, open to anyone holding its link (spec #1330).
    path("shared/<str:token>/video.mp4", shared_file),
    # Julian's video in the offer's box, and its first frame, open to anyone (ticket #2116).
    path("shared/note/<str:token>/<str:name>", public_file),
    *static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT),
]
