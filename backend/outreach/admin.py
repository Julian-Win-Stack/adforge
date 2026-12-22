from django.contrib import admin
from django.http import HttpRequest

from .models import Draft, Mailbox, OutreachMessage, OutreachThread, ShopLink, WritingRules


@admin.register(Mailbox)
class MailboxAdmin(admin.ModelAdmin[Mailbox]):
    """The inboxes outreach goes out from. Connected on the Connections page; looked at here,
    where the app password is never shown."""

    list_display = ["__str__", "kind", "has_app_password"]
    fields = ["kind", "address", "has_app_password"]
    readonly_fields = ["kind", "address", "has_app_password"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @admin.display(boolean=True, description="App password saved")
    def has_app_password(self, mailbox: Mailbox) -> bool:
        return bool(mailbox.app_password_encrypted)


@admin.register(OutreachThread)
class OutreachThreadAdmin(admin.ModelAdmin[OutreachThread]):
    list_display = ["__str__", "shop_email", "mailbox", "pile", "never_write", "auto_replied_at"]
    list_filter = ["pile", "never_write", "mailbox"]
    search_fields = ["shop_name", "shop_email", "website"]
    raw_id_fields = ["session"]


@admin.register(OutreachMessage)
class OutreachMessageAdmin(admin.ModelAdmin[OutreachMessage]):
    list_display = ["thread", "sender", "at", "pile", "interest", "letter"]
    list_filter = ["sender", "pile"]
    list_select_related = ["thread"]
    search_fields = ["thread__shop_name", "thread__shop_email"]
    raw_id_fields = ["thread"]


@admin.register(ShopLink)
class ShopLinkAdmin(admin.ModelAdmin[ShopLink]):
    list_display = [
        "shop_name",
        "email",
        "product_search",
        "made_at",
        "opened_at",
        "started_at",
        "switched_off_at",
    ]
    search_fields = ["shop_name", "email", "other_email"]
    readonly_fields = ["token"]
    raw_id_fields = ["thread", "account"]


@admin.register(Draft)
class DraftAdmin(admin.ModelAdmin[Draft]):
    list_display = ["thread", "kind", "state", "made_at", "sent_at"]
    list_filter = ["kind", "state"]
    list_select_related = ["thread"]
    search_fields = ["thread__shop_name", "thread__shop_email"]
    raw_id_fields = ["thread"]


@admin.register(WritingRules)
class WritingRulesAdmin(admin.ModelAdmin[WritingRules]):
    """The four boxes of "How I write to shops": always these four, so none is added or
    deleted."""

    list_display = ["kind", "saved_at"]
    readonly_fields = ["kind", "saved_at"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: WritingRules | None = None) -> bool:
        return False
