"""Product options (#780): the versions a page sells under one listing (two stones, four
colours, three sizes), in the page's own names, as the photo picker names them
(`Product.product_options`). Each library item and product photo records the option it shows, or
none ("") when it shows no single one (packaging, a size chart, every option together), which
is usable for every option. Once the shop owner picks an option for the ad
(`Job.chosen_plan["product_option"]`), everything that picks product photos is offered only
that option's photos and those usable for every option (`usable`, `usable_photos`). "All", or
no option chosen, narrows nothing.

What it doesn't stop: a look frame from a page video records no option, so it stays usable
for every option, and a picture the producer makes from its own words has none either."""

import re
from collections.abc import Sequence
from typing import Any

from django.db.models import Q, QuerySet

from . import choice_numbers
from .library import PictureLabel, available_library
from .models import Job, PhotoInAd, Product

# What a picture shows when it shows no single option, as the picker and the labelling call
# answer it; kept as "".
ALL = "all"
OWNER_SELECTED = "product_option_owner_selected"
# Set when a take saved the option from the owner's own words, not from a tap on the card.
OPTION_IN_WORDS = "product_option_in_words"


def names(options: Sequence[str]) -> list[str]:
    """`options` as the job keeps them: each stripped, once (ignoring case), never `ALL`."""
    kept: list[str] = []
    for option in (" ".join(each.split()) for each in options):
        if option and option.casefold() != ALL and option.casefold() not in _folded(kept):
            kept.append(option)
    return kept


def _folded(options: Sequence[str]) -> list[str]:
    return [option.casefold() for option in options]


def kept_as(answered: str, options: Sequence[str]) -> str:
    """A picture's option as answered, as the library keeps it: the job's own name for it,
    or "" for `ALL`. Raises ValueError for one that is neither."""
    if answered.strip().casefold() == ALL:
        return ""
    for option in options:
        if option.casefold() == answered.strip().casefold():
            return option
    raise ValueError(f"{answered!r} isn't one of the product's options")


def answer(job: Job) -> Any:
    """The numbered option choices a call answers with, stored using their names."""
    return choice_numbers.answer(job.product.product_options, other=ALL)


def listing(job: Job) -> str:
    return choice_numbers.listing(job.product.product_options, other=ALL)


def offered(job: Job) -> bool:
    """Whether the page sells more than one option."""
    return len(job.product.product_options) > 1


def chosen(job: Job) -> str:
    """The chosen option as the page names it, or "" when the ad shows all options."""
    return named(job, job.product_option or owner_choice(job))


def owner_choice(job: Job) -> str | None:
    """Use an explicit choice or a historical choice with no recorded provenance."""
    plan = job.chosen_plan or {}
    option = plan.get("product_option")
    if plan.get(OWNER_SELECTED) is False or not isinstance(option, str):
        return None
    return option


def chosen_in_words(job: Job) -> bool:
    """Whether the ad's option was taken from the owner's own words, not a tap on the card."""
    return bool((job.chosen_plan or {}).get(OPTION_IN_WORDS))


def named(job: Job, said: object) -> str:
    """The option of `job` that `said` names, ignoring case, as the job names it; "" for
    anything else, such as "all" of them or nothing."""
    return named_in(job.product.product_options, said)


def named_in(options: Sequence[str], said: object) -> str:
    """Find the exact name of a listed option, ignoring case."""
    if not isinstance(said, str):
        return ""
    folded = said.strip().casefold()
    return next((each for each in options if each.casefold() == folded), "")


# Quote and inch marks people type in place of one another.
_MARKS = str.maketrans(
    {mark: '"' for mark in "\u201c\u201d\u2033\u02ba\u201e\uff02"}
    | {mark: "'" for mark in "\u2018\u2019\u2032\u02b9\u201a"}
)


def _plain(words: str) -> str:
    return " ".join(words.translate(_MARKS).replace("''", '"').casefold().split())


def named_in_words(options: Sequence[str], said: object) -> str:
    """The one listed option the owner's words name: the whole words, or an option name found
    inside them, ignoring case, spacing and the kind of quote or inch mark. A name inside a
    longer matching name counts as that longer one. Two different options named: ""."""
    if not isinstance(said, str):
        return ""
    if exact := named_in(options, said):
        return exact
    words = _plain(said)
    if not words:
        return ""
    plain = {option: _plain(option) for option in options}
    if exact := next((option for option, name in plain.items() if name == words), ""):
        return exact
    found = [
        option
        for option, name in plain.items()
        if name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", words)
    ]
    found = [
        option
        for option in found
        if not any(other != option and plain[option] in plain[other] for other in found)
    ]
    return found[0] if len(found) == 1 else ""


def usable[Labelled: PictureLabel](
    job: Job, items: Sequence[Labelled], *, option: str | None = None
) -> list[Labelled]:
    """The items usable for the current or newly resolved option, including shared items."""
    if option is None:
        option = chosen(job)
    return [item for item in items if not option or item.option in ("", option)]


def usable_photos(job: Job, photos: QuerySet[PhotoInAd]) -> QuerySet[PhotoInAd]:
    """`photos` narrowed as `usable` narrows library items."""
    option = chosen(job)
    return photos if not option else photos.filter(Q(option="") | Q(option=option))


def shown_in(job: Job, option: str) -> bool:
    """Whether any product photo of `job` shows `option` itself: one labelled with it."""
    return (
        available_library(job.product).filter(option=option).exists()
        or job.product.photos.filter(option=option, from_customer=False).exists()
    )


def any_labelled(job: Job) -> bool:
    """Whether any product photo of `job` shows a single option: one labelled with one."""
    return (
        available_library(job.product).exclude(option="").exists()
        or job.product.photos.filter(from_customer=False).exclude(option="").exists()
    )


def shown_names(job: Job) -> list[str]:
    """The option names carried by the product's photos and library items."""
    return _labels(job.product)


def _labels(product: Product) -> list[str]:
    library_labels = available_library(product).exclude(option="").values_list("option", flat=True)
    photo_labels = (
        product.photos.filter(from_customer=False)
        .exclude(option="")
        .values_list("option", flat=True)
    )
    return list(dict.fromkeys([*library_labels, *photo_labels]))


def photographed_options_help(
    shown: Sequence[str], listed: Sequence[str], *, when_none_listed: str
) -> str:
    """Describe what the photos show and help the agent pick from current options."""
    if not shown:
        return when_none_listed
    summary = f"The photos show {', '.join(repr(option) for option in shown)}."
    choices = [option for option in shown if option in listed]
    if not choices:
        return f"{summary} {when_none_listed}"
    if len(choices) == len(shown):
        return f"{summary} Choose one of these options."
    selectable = ", ".join(repr(option) for option in choices)
    return f"{summary} The page still offers {selectable}. Choose one of those options."


def in_the_photos(product: Product) -> str:
    """For the Producer before it writes an Ideas card: which of the page's options the
    photos show, with the library numbers that show each, and the ones no photo shows. ""
    when the page sells one option or no photo shows a single one, as the card's refusal
    of an option no photo shows doesn't apply then either. It is about the product, shared
    by the chat's ads; what one ad may draw from is that ad's own business."""
    options = product.product_options
    photographed = set(_labels(product))
    if len(options) < 2 or not photographed:
        return ""
    numbers: dict[str, list[int]] = {}
    for option, number in (
        available_library(product)
        .exclude(option="")
        .order_by("number")
        .values_list("option", "number")
    ):
        numbers.setdefault(option, []).append(number)
    shown = [
        f"{option} (library {', '.join(map(str, numbers[option]))})"
        if option in numbers
        else option
        for option in options
        if option in photographed
    ]
    lines = [
        "For an Ideas card, product options in the photos: "
        f"{', '.join(shown) or 'none of the page options'}."
    ]
    if missing := [option for option in options if option not in photographed]:
        lines.append(f"No photo shows {_either(missing)}.")
    return " ".join(lines)


def _either(options: Sequence[str]) -> str:
    return options[0] if len(options) == 1 else f"{', '.join(options[:-1])} or {options[-1]}"
