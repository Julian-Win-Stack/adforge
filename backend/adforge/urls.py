from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from chat.sharing import shared_file

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/", include("accounts.urls")),
    path("api/", include("chat.urls")),
    path("api/", include("jobs.urls")),
    path("api/", include("bench.urls")),
    path("api/", include("activity.urls")),
    path("api/outreach/", include("outreach.urls")),
    # A shared video, open to anyone holding its link (spec #1330).
    path("shared/<str:token>/video.mp4", shared_file),
    *static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT),
]
