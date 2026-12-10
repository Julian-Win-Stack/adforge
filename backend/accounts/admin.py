from django.contrib import admin

from .models import AdAllowance, MoreAdsAsk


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
