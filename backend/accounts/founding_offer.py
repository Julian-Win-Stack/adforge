"""The founding offer (spec #1544): its settings, the words a shop sees, and the Terms.

Staff change every number and word on the Offer page and a save is live at once. Texts keep
their placeholders ({ads}, {price}, ...) and are filled here, on the server, when they are
shown, so a new price changes every sentence without touching the texts.
"""

import re
from pathlib import Path
from typing import Any

from django.contrib.auth.models import User
from django.db import models, transaction
from django.utils import timezone

from . import ad_limit
from .models import OfferSettings, TermsVersion

STARTING_TERMS = Path(__file__).parent / "starting_terms.md"

NUMBERS = {"ads_a_month": "Ads a month", "price": "Price", "spots": "Spots"}

# Every text field, its name on the Offer page, and the placeholders it may use beyond the
# numbers every text may use.
_EVERY_TEXT = {"ads", "price", "spots", "free_ads"}
TEXTS: dict[str, tuple[str, set[str]]] = {
    "before_lines": ("Lines before launch", set()),
    "before_button": ("Button before launch", set()),
    "before_small_print": ("Small print before launch", {"terms"}),
    "after_lines": ("Lines after launch", set()),
    "after_button": ("Button after launch", set()),
    "after_small_print": ("Small print after launch", {"terms"}),
    "saved_line": ("Line once the card is saved", set()),
    "failed_line": ("Line after a failed charge", set()),
    "failed_button": ("Button after a failed charge", set()),
    "receipt_subject": ("Receipt email subject", set()),
    "receipt_body": ("Receipt email", {"month_end"}),
    "failed_subject": ("Failed charge email subject", set()),
    "failed_body": ("Failed charge email", {"link"}),
    "terms": ("Terms", set()),
}

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class Refused(Exception):
    """A save that can't be kept: says which field and why, in a plain sentence."""

    def __init__(self, field: str, sentence: str) -> None:
        super().__init__(sentence)
        self.field = field
        self.sentence = sentence


def current() -> OfferSettings:
    """The offer's settings. A box starts with them (migration 0008); a database emptied
    since gets the starting values back on first read."""
    offer, _ = OfferSettings.objects.get_or_create(pk=1)
    return offer


def current_terms() -> TermsVersion:
    """The Terms shops agree to now: the newest version."""
    newest = TermsVersion.objects.order_by("-number").first()
    if newest is not None:
        return newest
    text = STARTING_TERMS.read_text().rstrip("\n")
    version, _ = TermsVersion.objects.get_or_create(number=1, defaults={"text": text})
    return version


def fill(text: str, offer: OfferSettings, **more: str) -> str:
    """The text with its placeholders filled: the numbers, and any of `more`. A placeholder
    it has no value for, such as {terms} that the page turns into a link, stays as it is."""
    values = {
        "ads": str(offer.ads_a_month),
        "price": f"${offer.price}",
        "spots": str(offer.spots),
        "free_ads": str(ad_limit.FREE_ADS),
        **more,
    }
    return _PLACEHOLDER.sub(lambda found: values.get(found[1], found[0]), text)


def as_json(offer: OfferSettings) -> dict[str, Any]:
    """What the Offer page edits: every number and text, the Terms included."""
    terms = current_terms()
    settings: dict[str, Any] = {name: getattr(offer, name) for name in NUMBERS}
    settings |= {name: getattr(offer, name) for name in TEXTS if name != "terms"}
    settings["terms"] = terms.text
    return {
        "settings": settings,
        "terms_version": terms.number,
        "terms_saved_at": terms.saved_at,
        "launched_at": offer.launched_at,
        "free_ads": ad_limit.FREE_ADS,
    }


# Far above any real offer, and inside the column.
LARGEST_NUMBER = 1_000_000


def _number(field: str, value: Any) -> int:
    if isinstance(value, str) and re.fullmatch(r"\s*[0-9]+\s*", value):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Refused(field, f"{NUMBERS[field]} must be a whole number above 0.")
    if value > LARGEST_NUMBER:
        raise Refused(field, f"{NUMBERS[field]} must be {LARGEST_NUMBER:,} or less.")
    return value


def _text(field: str, value: Any) -> str:
    label, own = TEXTS[field]
    if not isinstance(value, str) or not value.strip():
        raise Refused(field, f"{label} can't be empty.")
    text: str = value
    allowed = _EVERY_TEXT | own
    for name in _PLACEHOLDER.findall(text):
        if name not in allowed:
            usable = ", ".join(f"{{{one}}}" for one in sorted(allowed))
            raise Refused(
                field, f"{label} has {{{name}}}, which isn't a placeholder here. Use {usable}."
            )
    if "{" in _PLACEHOLDER.sub("", text) or "}" in _PLACEHOLDER.sub("", text):
        raise Refused(
            field, f"{label} has a {{ or }} that isn't part of a placeholder such as {{ads}}."
        )
    column = None if field == "terms" else OfferSettings._meta.get_field(field)
    longest = column.max_length if isinstance(column, models.Field) else None
    if longest is not None and len(text) > longest:
        raise Refused(field, f"{label} is too long: keep it under {longest} characters.")
    # Lines are one per line: a box never draws an empty one.
    if field.endswith("_lines"):
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    return text.replace("\r\n", "\n")


STALE_TERMS = (
    "The Terms were saved somewhere else since you opened this page. Reload it to see them,"
    " then make your change again."
)


def save(changes: dict[str, Any], by: User) -> OfferSettings:
    """Keeps every number and text in `changes` (others stay as they are), or none of them
    when one is refused. A changed Terms text becomes a new version; with `terms_version`
    sent, it is refused when that is no longer the newest, so an old page can't undo a newer
    save."""
    numbers = {name: _number(name, changes[name]) for name in NUMBERS if name in changes}
    texts = {name: _text(name, changes[name]) for name in TEXTS if name in changes}
    terms = texts.pop("terms", None)
    with transaction.atomic():
        offer = current()
        offer = OfferSettings.objects.select_for_update().get(pk=offer.pk)
        newest = current_terms()
        based_on = changes.get("terms_version")
        if terms is not None and based_on is not None and based_on != newest.number:
            raise Refused("terms", STALE_TERMS)
        if any(getattr(offer, name) != value for name, value in numbers.items()):
            offer.numbers_changed_at = timezone.now()
        for name, value in (numbers | texts).items():
            setattr(offer, name, value)
        offer.save()
        if terms is not None and terms != newest.text:
            TermsVersion.objects.create(number=newest.number + 1, text=terms, saved_by=by)
    return offer


def public_terms() -> dict[str, Any]:
    """The Terms as anyone reads them: filled, with when they were last updated."""
    terms, offer = current_terms(), current()
    numbers = offer.numbers_changed_at
    updated = max(terms.saved_at, numbers) if numbers else terms.saved_at
    return {"text": fill(terms.text, offer), "updated_at": updated}
