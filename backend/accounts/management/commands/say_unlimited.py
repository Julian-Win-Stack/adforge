"""Puts the words of ticket #2110 on this machine's saved offer and Terms: a shop with a card
reads "unlimited", never the monthly number."""

import re
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts import founding_offer
from accounts.models import OfferSettings

# The row before launch as machines started with it, and the row after launch that goes
# away.
BEFORE_ROW = (
    "{ads} free video ads now | Free until the day we launch, in a few weeks. Need more before"
    " then? Ask us and we add more, free."
)
AFTER_ROW = "Need more than {ads}? | Email us and we add more for a small extra price."
# The end of the fixes row that hinted at a limit, and what it becomes.
FIXES = (
    "as many times as you want, and the fixes don't use up your limit.",
    "as many times as you want.",
)
# The line once the card is saved, in each wording a machine started with or was given.
SAVED_LINES = (
    "Your card is saved. You have {ads} ads a month, free until launch day.",
    "Your card is saved. You have {ads} ads, free until launch day.",
)
# The words that tell the number in a Terms paragraph, and what each becomes.
TERMS = {
    "5.1": (
        "may generate up to {ads} Ads in each Monthly period, at no charge, until Launch Day",
        "may generate Ads at no charge until Launch Day, subject to section 4.3",
    ),
    "5.4": (
        "during which your Account may generate up to {ads} Ads",
        "during which your Account may generate Ads, subject to section 4.3",
    ),
}


def _starting(field: str) -> str:
    """The text a new machine starts with."""
    return str(getattr(OfferSettings(), field))


def _new_text(field: str, saved: str) -> str:
    if field in ("before_lines", "after_lines"):
        saved = saved.replace(*FIXES)
    rows = saved.split("\n")
    if field == "before_lines":
        new_row = _starting(field).split("\n")[1]
        return "\n".join(new_row if row == BEFORE_ROW else row for row in rows)
    if field == "after_lines":
        return "\n".join(row for row in rows if row != AFTER_ROW)
    if field == "saved_line":
        return _starting(field) if saved in SAVED_LINES else saved
    if field == "terms":
        for old, new in TERMS.values():
            saved = saved.replace(old, new)
    return saved


def _tells_the_number(text: str, ads: int) -> bool:
    """Whether the text gives the monthly number, as {ads} or typed in digits. A bare number
    can be a price or days, so digits count only beside words about ads."""
    typed = rf"\b{ads} (free|((more|video) )*ads)\b|need more than {ads}\b"
    return "{ads}" in text or bool(re.search(typed, text, re.IGNORECASE))


def _left_alone(field: str, new: str, ads: int) -> list[str]:
    """The names of what staff reworded in this text: the new words aren't in it, or it still
    tells the monthly number (`ads`)."""
    label = founding_offer.TEXTS[field][0]
    if field == "terms":
        named = [f"{label} {number}" for number, (_, said) in TERMS.items() if said not in new]
        return named or ([label] if _tells_the_number(new, ads) else [])
    reworded = (
        field == "before_lines" and _starting(field).split("\n")[1] not in new.split("\n")
    ) or (field == "saved_line" and new != _starting(field))
    return [label] if reworded or _tells_the_number(new, ads) else []


class Command(BaseCommand):
    help = (
        'Say "unlimited" on this machine\'s saved offer and Terms where a shop read the monthly'
        " number. Prints what would change; --apply saves it."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--apply", action="store_true", help="Save the changes.")

    def handle(self, *args: Any, **options: Any) -> None:
        with transaction.atomic():
            # Locked, so a save on the Offer page meanwhile is neither lost nor overwritten.
            pk = founding_offer.current().pk
            offer = OfferSettings.objects.select_for_update().get(pk=pk)
            terms = founding_offer.current_terms()
            changed: dict[str, Any] = {}
            left_alone: list[str] = []
            for field, (label, _) in founding_offer.TEXTS.items():
                now = terms.text if field == "terms" else getattr(offer, field)
                new = _new_text(field, now)
                left_alone += _left_alone(field, new, offer.ads_a_month)
                if new != now:
                    changed[field] = new
                    self.stdout.write(f"== {label}\n-- now\n{now}\n-- new\n{new}\n")
            if left_alone:
                self.stdout.write(
                    "Left alone, since staff reworded it. Read it on the Offer page: "
                    + ", ".join(left_alone)
                )
            if not changed:
                self.stdout.write("Nothing to change.")
                return
            if not options["apply"]:
                self.stdout.write("Nothing was saved. Run it with --apply to save this.")
                return
            try:
                founding_offer.save(changed | {"terms_version": terms.number}, by=None)
            except founding_offer.Refused as refused:
                raise CommandError(f"Nothing was changed.\n{refused.sentence}") from refused
        self.stdout.write(f"Saved {len(changed)} texts.")
