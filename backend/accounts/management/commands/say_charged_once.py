"""Puts the words of ticket #2090 on this machine's saved offer and Terms: the offer is charged
once and doesn't renew, and downloading needs a card."""

import re
from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts import founding_offer
from accounts.models import OfferSettings

# Whole texts that tell the charge: each becomes its new starting text.
WHOLE = (
    "before_button_note",
    "before_small_print",
    "after_button_note",
    "after_small_print",
    "receipt_body",
)
# Sentences that spoke of more than one charge, as every machine started with them: one staff
# reworded is kept.
FIRST_WORDS = {
    "failed_line": "We couldn't charge your card. Pay {price} to keep your {ads} ads a month.",
    "failed_body": "We tried to charge your card {price} for your first month of AdForge and it"
    " didn't go through. You can pay here: {link}",
}
# Boxes of rows: only the row that tells the charge changes.
ROWS = ("before_lines", "after_lines")

# The Terms paragraphs that change, by number.
PARAGRAPHS = {
    "5.2": "5.2 Authorization to charge. By adding a payment method to your Account, you authorize"
    " AdForge, through its Payment Processor, to charge that payment method a single payment of"
    ' {price} (the "Monthly Charge") on Launch Day.',
    "5.5": "5.5 No renewal. The Monthly Charge is a one-time payment for one Monthly period. Your"
    " plan does not renew, and AdForge will not charge your payment method again unless you buy"
    " another Monthly period in the Service. Before Launch Day you can cancel at any time by"
    " emailing hello@adforge.media, and you will not be charged.",
    "5.8": "5.8 Accounts opened on or after Launch Day. On or after Launch Day, the price shown in"
    " the Service at the time of purchase is charged once, at the time of purchase, and pays for"
    " one Monthly period beginning on that date. It does not renew. Sections 5.5 and 5.6 apply to"
    " that payment.",
}
# Words in other Terms paragraphs that count more than one charge, and what each becomes.
ONE_CHARGE = {
    "5.3": ("each Monthly Charge", "the Monthly Charge"),
    "5.4": ("Each Monthly Charge", "The Monthly Charge"),
    "5.7": ("the first Monthly Charge", "the Monthly Charge"),
}
SUBJECT_TO = "Downloading an Ad is subject to section 4.4."


class NotFound(Exception):
    """A row or paragraph to change isn't there exactly once; says which."""


def _starting(field: str) -> str:
    """The text a new machine starts with."""
    return str(getattr(OfferSettings(), field))


def _tells_the_charge(row: str) -> bool:
    """Whether the row's bold lead, before the "|", names the price."""
    return bool(re.search(r"\{price\}|\$\d", row.partition("|")[0]))


# Words that say the card is charged again and again.
_REPEATS = re.compile(
    r"(\{price\}|\$\d+) (a|per) month|(each|every) month|until you cancel|monthly charge",
    re.IGNORECASE,
)


def with_charge_row(field: str, saved: str) -> str:
    """The box with its one charge row replaced by the starting text's; the headline and every
    other row stay as they are. Refused when one of those still tells a repeating charge: the row
    found may then be the wrong one, and the box would say two things."""
    starting = _starting(field)
    [new_row] = [row for row in starting.split("\n")[1:] if _tells_the_charge(row)]
    rows = saved.split("\n")
    found = [at for at, row in enumerate(rows) if at > 0 and _tells_the_charge(row)]
    label = founding_offer.TEXTS[field][0]
    if len(found) != 1:
        raise NotFound(f"{label}: found {len(found)} rows that tell the charge, not 1.")
    rows[found[0]] = new_row
    for row in rows:
        if _REPEATS.search(row):
            raise NotFound(f'{label}: another row tells a repeating charge: "{row}"')
    return "\n".join(rows)


def _paragraphs(terms: str, number: str) -> list[re.Match[str]]:
    """The paragraphs of the Terms with this number: up to an empty line, a heading or the next
    numbered paragraph."""
    start = rf"^{re.escape(number)}[ \t]"
    return list(re.finditer(rf"{start}.*(?:\n(?!\s*$|#|\d+\.\d+[ \t]).+)*", terms, re.MULTILINE))


def _paragraph(terms: str, number: str) -> re.Match[str]:
    found = _paragraphs(terms, number)
    if len(found) != 1:
        raise NotFound(f"Terms: found {len(found)} paragraphs {number}, not 1.")
    return found[0]


def _put(terms: str, at: re.Match[str], text: str) -> str:
    return terms[: at.start()] + text + terms[at.end() :]


def _with_one_charge(terms: str, number: str) -> str:
    """The Terms with this paragraph speaking of one Monthly Charge, its other words as they are."""
    many, one = ONE_CHARGE[number]
    saved = _paragraph(terms, number)
    found = saved[0].count(many)
    if found == 0 and one in saved[0]:
        return terms
    if found != 1:
        raise NotFound(f'Terms {number}: found "{many}" {found} times, not once.')
    return _put(terms, saved, saved[0].replace(many, one))


def with_new_paragraphs(terms: str) -> str:
    """The Terms with 5.2, 5.5 and 5.8 replaced, 5.3, 5.4 and 5.7 speaking of one charge, 7.1
    ending on where downloading is told, and 4.4 after 4.3. Paragraphs still in the starting
    Terms' words stay: those say one payment with no renewal already, under the name they give the
    charge. Refused when only some still do, since the charge would go by two names."""
    starting = founding_offer.STARTING_TERMS.read_text()
    kept = [n for n in PARAGRAPHS if _paragraph(terms, n)[0] == _paragraph(starting, n)[0]]
    if not kept and "Remove my card" in _paragraph(terms, "5.5")[0]:
        raise NotFound("Terms: say_fourteen_days has put newer words there.")
    if not kept:
        for number, text in PARAGRAPHS.items():
            terms = _put(terms, _paragraph(terms, number), text)
        for number in ONE_CHARGE:
            terms = _with_one_charge(terms, number)
    elif len(kept) < len(PARAGRAPHS):
        raise NotFound(
            f"Terms: of {', '.join(PARAGRAPHS)}, only {', '.join(kept)} are as they"
            " started, so the charge would go by two names."
        )
    owning = _paragraph(terms, "7.1")
    if SUBJECT_TO not in owning[0]:
        terms = _put(terms, owning, f"{owning[0].rstrip()} {SUBJECT_TO}")
    before = _paragraph(terms, "4.3")
    downloading = _paragraph(starting, "4.4")[0]
    if not _paragraphs(terms, "4.4"):
        return _put(terms, before, f"{before[0]}\n\n{downloading}")
    if _paragraph(terms, "4.4")[0] != downloading:
        raise NotFound("Terms: there is a paragraph 4.4 already, with other words.")
    return terms


def changes(offer: OfferSettings, terms: str) -> dict[str, tuple[str, str]]:
    """Each text that changes, as (now, new). Refused (NotFound), naming everything missing, when
    a row or paragraph isn't there exactly once."""
    texts = {field: (getattr(offer, field), "") for field in (*ROWS, *WHOLE, *FIRST_WORDS)}
    texts["terms"] = (terms, "")
    missing = []
    for field, (now, _) in texts.items():
        try:
            if field in ROWS:
                new = with_charge_row(field, now)
            elif field == "terms":
                new = with_new_paragraphs(now)
            elif field in FIRST_WORDS and now != FIRST_WORDS[field]:
                new = now
            else:
                new = _starting(field)
        except NotFound as why:
            missing.append(str(why))
        else:
            texts[field] = (now, new)
    if missing:
        raise NotFound("\n".join(missing))
    return {field: (now, new) for field, (now, new) in texts.items() if now != new}


class Command(BaseCommand):
    help = (
        "Say on this machine's saved offer and Terms that the card is charged once with no"
        " renewal, and that downloading needs a card. Prints what would change; --apply saves it."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--apply", action="store_true", help="Save the changes.")

    def handle(self, *args: Any, **options: Any) -> None:
        with transaction.atomic():
            # Locked, so a save on the Offer page meanwhile is neither lost nor overwritten.
            pk = founding_offer.current().pk
            offer = OfferSettings.objects.select_for_update().get(pk=pk)
            terms = founding_offer.current_terms()
            try:
                changed = changes(offer, terms.text)
            except NotFound as missing:
                raise CommandError(f"Nothing was changed.\n{missing}") from missing
            for field, (now, new) in changed.items():
                label = founding_offer.TEXTS[field][0]
                self.stdout.write(f"== {label}\n-- now\n{now}\n-- new\n{new}\n")
            if not changed:
                self.stdout.write("Nothing to change: the new words are there already.")
                return
            if not options["apply"]:
                self.stdout.write("Nothing was saved. Run it with --apply to save this.")
                return
            new_texts: dict[str, Any] = {field: new for field, (_, new) in changed.items()}
            try:
                founding_offer.save(new_texts | {"terms_version": terms.number}, by=None)
            except founding_offer.Refused as refused:
                raise CommandError(f"Nothing was changed.\n{refused.sentence}") from refused
        self.stdout.write(f"Saved {len(changed)} texts.")
