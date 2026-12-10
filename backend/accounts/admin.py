from django.contrib import admin

from .models import AdAllowance


@admin.register(AdAllowance)
class AdAllowanceAdmin(admin.ModelAdmin[AdAllowance]):
    """Ads staff added to an account beyond its free ones (spec #1535). Mistakes are
    corrected here."""

    list_display = ["user", "added"]
    search_fields = ["user__email", "user__username"]
    raw_id_fields = ["user"]
