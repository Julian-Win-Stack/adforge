"""Puts the words Julian approved on Dec 31 2026 on this machine's saved offer box, Terms and "How
I write to shops": nothing is charged for at least 14 days, he emails before any charge, and a
shop removes its card itself (ADR 0073)."""

import importlib
import re
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts import founding_offer
from accounts.management.commands.say_charged_once import PARAGRAPHS, _paragraphs
from accounts.models import OfferSettings
from outreach import drafts, tasks, writing
from outreach.models import WritingRules

migration = importlib.import_module("outreach.migrations.0023_fourteen_days_words")

# What the box said before, without its headline: only these words are replaced, so what Julian
# wrote since stays.
OLD_ROWS = (
    "Nothing is charged today\n"
    "Then {price} for one month of unlimited videos, no auto renewal | Is {price} a problem? Email"
    " hello@adforge.media for a discount.\n"
    "Money back for 14 days"
)
OLD_WORDS = {
    "before_button_note": "Changed your mind before launch? Email us and you are not charged.",
    "before_small_print": ".",
}

# The Terms paragraphs that change, by number: the words before, and the new ones.
TERMS = {
    "5.2": (
        PARAGRAPHS["5.2"],
        "5.2 Authorization to charge. By adding a payment method to your Account, you authorize"
        " AdForge, through its Payment Processor, to charge that payment method a single payment"
        ' of {price} (the "Monthly Charge") on a day AdForge chooses, not sooner than 14 days'
        " after you add the payment method.",
    ),
    "5.3": (
        "5.3 Launch Day. AdForge chooses Launch Day at its discretion. We email you on Launch Day."
        " You will receive a receipt by email when the Monthly Charge is made.",
        "5.3 When we charge. The Monthly Charge may be made before, on or after Launch Day. We"
        " email you before the Monthly Charge is made, and you will receive a receipt by email"
        " when it is made. If it is made before Launch Day, it takes the place of the Ads at no"
        " charge under section 5.1 from that day.",
    ),
    "5.5": (
        PARAGRAPHS["5.5"],
        "5.5 No renewal. The Monthly Charge is a one-time payment for one Monthly period. Your"
        " plan does not renew, and AdForge will not charge your payment method again unless you"
        " buy another Monthly period in the Service. Before the Monthly Charge is made you can"
        " cancel at any time by pressing Remove my card in the Service or by emailing"
        " hello@adforge.media, and you will not be charged.",
    ),
    "5.7": (
        "5.7 Changing or removing your payment method. To change or remove your payment method, or"
        " to ask any question about a charge, contact us at hello@adforge.media. If your payment"
        " method is removed before the Monthly Charge is made, you will not be charged, and your"
        " benefits under the Founding Shop Offer will end.",
        "5.7 Changing or removing your payment method. To remove your payment method, press Remove"
        " my card in the account menu of the Service, or email hello@adforge.media. To change it,"
        " or to ask any question about a charge, contact us at hello@adforge.media. If your payment"
        " method is removed before the Monthly Charge is made, you will not be charged, and your"
        " benefits under the Founding Shop Offer will end.",
    ),
}

# The boxes whose emails tell a shop about adding a card, with the text each starts with.
_TOLD = {
    WritingRules.Kind.VIDEO_READY: writing.VIDEO_READY,
    WritingRules.Kind.UNCLEAR_REPLY: writing.UNCLEAR_REPLY,
    WritingRules.Kind.ASKED_FOR: writing.ASKED_FOR,
}
# Words that say the card is charged at launch.
_AT_LAUNCH = re.compile(r"charged?[^.\n]*\blaunch", re.IGNORECASE)


def _still_old(kind: str, text: str) -> bool:
    """Whether a box's emails may still tell the old charge: it says launch day, or lacks one of
    the new sentences its starting text has."""
    starting = _TOLD.get(WritingRules.Kind(kind))
    if starting is None:
        return False
    expected = [new for new in migration.NEW_WORDS.values() if new in starting]
    return bool(_AT_LAUNCH.search(text)) or any(new not in text for new in expected)


def _starting(field: str) -> str:
    """The text a new machine starts with."""
    return str(getattr(OfferSettings(), field))


def _same(one: str, other: str, offer: OfferSettings) -> bool:
    """Whether a shop reads the same in both, however the price is written in them."""
    return founding_offer.fill(one, offer).split() == founding_offer.fill(other, offer).split()


def _new_box_text(field: str, saved: str, offer: OfferSettings) -> str | None:
    """The new words for a text of the box, or None when it holds words we don't know."""
    new, old, headline = _starting(field), OLD_WORDS.get(field, ""), ""
    if field == "before_lines":
        headline, _, saved = saved.partition("\n")
        new, old = new.partition("\n")[2], OLD_ROWS
        headline += "\n"
    known = _same(saved, old, offer) or _same(saved, new, offer)
    return headline + new if known else None


def _new_terms(saved: str, offer: OfferSettings) -> str | None:
    """The Terms with every paragraph of TERMS new, or None when one of them holds words we don't
    know: half of them changed would say two things. Terms a new machine starts with have the new
    words already, under their own name for the charge."""
    starting = founding_offer.STARTING_TERMS.read_text()
    terms = saved
    for number, (old, new) in TERMS.items():
        found = _paragraphs(terms, number)
        if len(found) != 1:
            return None
        [now] = found
        if now[0] in (new, _paragraphs(starting, number)[0][0]):
            continue
        if not _same(now[0], old, offer):
            return None
        terms = terms[: now.start()] + new + terms[now.end() :]
    return terms


class Command(BaseCommand):
    help = (
        "Say on this machine's saved offer box, Terms and How I write to shops that nothing is"
        " charged for at least 14 days. Prints what would change; --apply saves it."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--apply", action="store_true", help="Save the changes.")

    def _show(self, label: str, now: str, new: str) -> None:
        self.stdout.write(f"== {label}\n-- now\n{now}\n-- new\n{new}\n")

    def handle(self, *args: Any, **options: Any) -> None:
        with transaction.atomic():
            # Locked, so a save on a page meanwhile is neither lost nor overwritten.
            offer = OfferSettings.objects.select_for_update().get(pk=founding_offer.current().pk)
            terms = founding_offer.current_terms()
            changed: dict[str, Any] = {}
            left_alone: list[str] = []
            for field in ("before_lines", *OLD_WORDS, "terms"):
                label = founding_offer.TEXTS[field][0]
                now = terms.text if field == "terms" else getattr(offer, field)
                new = (
                    _new_terms(now, offer) if field == "terms" else _new_box_text(field, now, offer)
                )
                if new is None:
                    left_alone.append(label)
                elif new != now:
                    changed[field] = new
                    self._show(label, now, new)
            boxes: dict[str, str] = {}
            for box in WritingRules.objects.select_for_update().order_by("kind"):
                new = migration.reworded(box.text)
                if new != box.text:
                    boxes[box.kind] = new
                    self._show(box.get_kind_display(), box.text, new)
                if _still_old(box.kind, new):
                    left_alone.append(box.get_kind_display())
            if left_alone:
                self.stdout.write(
                    "Left alone, whole or in part, since the words there are others."
                    " Change them by hand on Offer wording or How I write to shops: "
                    + ", ".join(left_alone)
                )
            if not changed and not boxes:
                self.stdout.write("Nothing to change.")
                return
            if not options["apply"]:
                self.stdout.write("Nothing was saved. Run it with --apply to save this.")
                return
            if changed:
                try:
                    founding_offer.save(changed | {"terms_version": terms.number}, by=None)
                except founding_offer.Refused as refused:
                    raise CommandError(f"Nothing was changed.\n{refused.sentence}") from refused
            for kind, text in boxes.items():
                writing.save_box(WritingRules.Kind(kind), text)
            again, edited = drafts.write_kinds_again(boxes)
        tasks.keep_drafts.delay()
        self.stdout.write(
            f"Saved {len(changed) + len(boxes)} texts. Waiting emails written again: {again}."
            f" Left as Julian edited them: {edited}."
        )
