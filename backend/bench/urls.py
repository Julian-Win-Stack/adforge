from django.urls import path

from . import api

urlpatterns = [
    path("sessions/<uuid:session_id>/bench-set/", api.bench_set),
]
