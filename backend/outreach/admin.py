from django.conf import settings
from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils import timezone

from . import shop_links
from .models import (
    AutomaticAd,
    Draft,
    EmailToRetry,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
    WritingRules,
)


@admin.register(Mailbox)
class MailboxAdmin(admin.ModelAdmin[Mailbox]):
    """The mailboxes outreach goes out from. Connected on the Connections page; looked at here,
    where the app password is never shown."""

    list_display = ["__str__", "kind", "has_app_password", "last_checked_at"]
    fields = ["kind", "address", "has_app_password", "last_checked_at", "problem"]
    readonly_fields = ["kind", "address", "has_app_password", "last_checked_at", "problem"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @admin.display(boolean=True, description="App password saved")
    def has_app_password(self, mailbox: Mailbox) -> bool:
        return bool(mailbox.app_password())


@admin.register(OutreachThread)
class OutreachThreadAdmin(admin.ModelAdmin[OutreachThread]):
    """Never deleted: it holds that a shop must not be written to again, and that the automatic
    reply already went."""

    list_display = ["__str__", "shop_email", "mailbox", "pile", "never_write", "auto_replied_at"]
    list_filter = ["pile", "never_write", "mailbox"]
    search_fields = ["shop_name", "shop_email", "website"]
    actions = ["make_shop_link"]

    @admin.action(description="Make the shop's own link")
    def make_shop_link(self, request: HttpRequest, threads: QuerySet[OutreachThread]) -> None:
        for thread in threads:
            link = shop_links.for_thread(thread)
            self.message_user(request, f"{link.shop_name}: {_address(request, link)}")

    def has_delete_permission(
        self, request: HttpRequest, obj: OutreachThread | None = None
    ) -> bool:
        return False


@admin.register(OutreachMessage)
class OutreachMessageAdmin(admin.ModelAdmin[OutreachMessage]):
    list_display = ["thread", "sender", "at", "pile", "interest", "letter"]
    list_filter = ["sender", "pile"]
    list_select_related = ["thread"]
    search_fields = ["thread__shop_name", "thread__shop_email"]
    raw_id_fields = ["thread"]


@admin.register(EmailToRetry)
class EmailToRetryAdmin(admin.ModelAdmin[EmailToRetry]):
    """Emails that couldn't be taken in yet. Deleting one gives up on it."""

    list_display = ["external_id", "mailbox", "since"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False


def _address(request: HttpRequest, link: ShopLink) -> str:
    base = settings.PUBLIC_APP_URL or request.build_absolute_uri("/")
    return shop_links.address(base, link)


@admin.register(ShopLink)
class ShopLinkAdmin(admin.ModelAdmin[ShopLink]):
    """The account can't be set by hand: a link only ever opens the account it made."""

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
    readonly_fields = ["token", "account"]
    raw_id_fields = ["thread"]
    actions = ["show_links", "switch_off", "switch_on"]

    @admin.action(description="Show the links")
    def show_links(self, request: HttpRequest, links: QuerySet[ShopLink]) -> None:
        for link in links:
            self.message_user(request, f"{link.shop_name}: {_address(request, link)}")

    @admin.action(description="Switch off")
    def switch_off(self, request: HttpRequest, links: QuerySet[ShopLink]) -> None:
        links.filter(switched_off_at=None).update(switched_off_at=timezone.now())

    @admin.action(description="Switch back on")
    def switch_on(self, request: HttpRequest, links: QuerySet[ShopLink]) -> None:
        links.update(switched_off_at=None)


@admin.register(Draft)
class DraftAdmin(admin.ModelAdmin[Draft]):
    list_display = ["thread", "kind", "state", "made_at", "sent_at"]
    list_filter = ["kind", "state"]
    list_select_related = ["thread"]
    search_fields = ["thread__shop_name", "thread__shop_email"]
    raw_id_fields = ["thread", "sessions", "last_message"]


@admin.register(AutomaticAd)
class AutomaticAdAdmin(admin.ModelAdmin[AutomaticAd]):
    list_display = ["shop_email", "started_at", "finished_at", "needs", "taken_over_at"]
    search_fields = ["shop_email", "thread__shop_name"]
    raw_id_fields = ["thread", "session"]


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


@admin.register(OutreachSettings)
class OutreachSettingsAdmin(admin.ModelAdmin[OutreachSettings]):
    """Looked at here; the switches themselves are on "How I write to shops"."""

    list_display = ["__str__", "automatic_reply_on_since", "automatic_ads_on_since"]
    readonly_fields = ["automatic_reply_on_since", "automatic_ads_on_since", "automatic_ads_by"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: OutreachSettings | None = None
    ) -> bool:
        return False
