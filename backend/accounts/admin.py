from django.contrib import admin
from django.http import HttpRequest

from .models import AdAllowance, Card, CardPage, MoreAdsAsk, OfferSettings, ShopPrice, TermsVersion


@admin.register(AdAllowance)
class AdAllowanceAdmin(admin.ModelAdmin[AdAllowance]):
    """How many free ads an account has (ticket #1988). Mistakes are corrected here."""

    list_display = ["user", "free_ads"]
    search_fields = ["user__email", "user__username"]
    raw_id_fields = ["user"]


@admin.register(ShopPrice)
class ShopPriceAdmin(admin.ModelAdmin[ShopPrice]):
    """Shops with a price of their own. Read only: staff set it on People, which also moves the
    shop's saved card."""

    list_display = ["user", "price", "set_at", "set_by"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: ShopPrice | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: ShopPrice | None = None) -> bool:
        return False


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


@admin.register(Card)
class CardAdmin(admin.ModelAdmin[Card]):
    """Cards on file for the founding offer (spec #1544). Staff remove a card on People,
    which also takes it off Stripe; this is for looking."""

    list_display = ["user", "brand", "last4", "saved_at", "paid_at", "failed_at", "removed_at"]
    readonly_fields = ["terms_version", "price", "ads_a_month", "page"]


@admin.register(CardPage)
class CardPageAdmin(admin.ModelAdmin[CardPage]):
    """Stripe card pages opened for shops, and what each agreed to when it tapped."""

    list_display = ["user", "kind", "stripe_id", "opened_at", "recorded_at"]
