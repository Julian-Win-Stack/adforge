from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from .models import Attachment, Message, Session, StaffNote


class MessageInline(admin.TabularInline[Message, Session]):
    model = Message
    fields = ["seq", "role", "level", "text", "created_at"]
    readonly_fields = ["seq", "role", "level", "text", "created_at"]
    extra = 0
    can_delete = False
    show_change_link = True


class AttachmentInline(admin.TabularInline[Attachment, Message]):
    model = Attachment
    fields = ["position", "kind", "file"]
    readonly_fields = ["position", "kind", "file"]
    extra = 0
    can_delete = False


@admin.register(Session)
class SessionAdmin(admin.ModelAdmin[Session]):
    list_display = ["__str__", "created_at", "deleted_at"]
    list_filter = [("deleted_at", admin.EmptyFieldListFilter)]
    search_fields = ["name"]
    readonly_fields = ["id", "created_at", "producer_model"]
    inlines = [MessageInline]


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin[Message]):
    list_display = ["session", "seq", "role", "text", "created_at"]
    list_select_related = ["session"]
    list_filter = ["role"]
    search_fields = ["text"]
    inlines = [AttachmentInline]


@admin.register(StaffNote)
class StaffNoteAdmin(admin.ModelAdmin[StaffNote]):
    """Read-only: staff write notes in the app."""

    list_display = ["session", "status_names", "updated_at", "updated_by"]
    list_filter = ["statuses"]
    list_select_related = ["session", "updated_by"]
    search_fields = ["text"]
    readonly_fields = ["session", "text", "statuses", "updated_at", "updated_by"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[StaffNote]:
        return super().get_queryset(request).prefetch_related("statuses")

    @admin.display(description="Statuses")
    def status_names(self, note: StaffNote) -> str:
        return ", ".join(one.name for one in note.ordered_statuses())

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: StaffNote | None = None) -> bool:
        return False
