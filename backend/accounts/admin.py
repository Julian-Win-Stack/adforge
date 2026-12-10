from django.contrib import admin
from django.http import HttpRequest

from .models import AdAllowance, MoreAdsAsk, OfferSettings, TermsVersion


@admin.register(AdAllowance)
class AdAllowanceAdmin(admin.ModelAdmin[AdAllowance]):
    """Ads staff added to an account beyond its free ones (spec #1535). Mistakes are
    corrected here."""

    list_display = ["user", "added"]
    search_fields = ["user__email", "user__username"]
    raw_id_fields = ["user"]


@admin.register(MoreAdsAsk)
class MoreAdsAskAdmin(admin.ModelAdmin[MoreAdsAsk]):
    """A shop's asks for more ads (spec #1535): open until staff add ads. Mistakes are
    corrected here."""

    list_display = ["user", "asked_at", "answered_at"]
    list_filter = [("answered_at", admin.EmptyFieldListFilter)]
    search_fields = ["user__email", "user__username"]
    raw_id_fields = ["user", "session"]


@admin.register(OfferSettings)
class OfferSettingsAdmin(admin.ModelAdmin[OfferSettings]):
    """The founding offer's numbers and words (spec #1544). Staff edit them on the Offer
    page, which checks placeholders; this is for mistakes."""

    list_display = ["__str__", "spots", "launched_at", "saved_at"]


@admin.register(TermsVersion)
class TermsVersionAdmin(admin.ModelAdmin[TermsVersion]):
    """Every saved text of the Terms (spec #1544). Read only: what a shop agreed to must
    stay as it was."""

    list_display = ["number", "saved_at", "saved_by"]
    readonly_fields = ["number", "text", "saved_at", "saved_by"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: TermsVersion | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: TermsVersion | None = None) -> bool:
        return False
