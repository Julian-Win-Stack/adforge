from django.contrib import admin
from django.db import models
from django.http import HttpRequest

from .models import PostAnswer, Row, Visit


class _ReadOnly[M: models.Model](admin.ModelAdmin[M]):
    """What a person did is kept as it was recorded: looked at here, never changed."""

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return False


@admin.register(Visit)
class VisitAdmin(_ReadOnly[Visit]):
    list_display = ["user", "started_at", "last_seen_at", "ended_at", "device", "browser"]
    search_fields = ["user__email", "user__username"]
    raw_id_fields = ["user"]


@admin.register(Row)
class RowAdmin(_ReadOnly[Row]):
    list_display = ["user", "kind", "at", "session"]
    list_filter = ["kind"]
    search_fields = ["user__email", "user__username"]
    raw_id_fields = ["user", "session", "shared_video", "sign_up_link", "invite"]


@admin.register(PostAnswer)
class PostAnswerAdmin(_ReadOnly[PostAnswer]):
    list_display = ["user", "job", "answer", "answered_at", "why_sent_at"]
    list_filter = ["answer"]
    search_fields = ["user__email", "user__username"]
    raw_id_fields = ["user", "job", "session"]
