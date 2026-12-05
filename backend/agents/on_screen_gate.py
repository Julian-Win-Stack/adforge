"""Refuse a library picture that failed the on-screen check wherever the Producer would show
it as itself: on the words page (and so the end card) and as a clip's starting picture. The
shop owner's own ask to show a named picture lets it through (jobs.on_screen_check)."""

import re

from chat.models import Message
from jobs import ad_words, library, notices, on_screen_check
from jobs.models import Job, Scene

from . import asked_changes, shop_photo_detail
from .models import ToolCall

# "picture 4", "photos 3 and 4", "library items #2, #5": every number in a list after the word.
_NAMED_PICTURES = re.compile(
    r"\b(?:pictures?|photos?|images?|library (?:items?|photos?|pictures?))[\s-]*"
    r"(?:numbers?\s*)?(#?\s*\d+(?:\s*(?:,|and|&|,\s*and)\s*#?\s*\d+)*)\b"
)
_SHOW = re.compile(r"\b(?:put|use|show|keep|add|place|make|want|like|go with|swap in)\b")
_NOT = re.compile(r"\b(?:don't|dont|do not|never|not|no|without|remove|drop|instead of)\b")


def shown_on_the_page(html: str, assets: ad_words.Assets) -> dict[str, str]:
    """The library pictures, by name, that `html` shows: every named picture it refers to,
    in an <img> or in CSS. The shop logo is no library picture."""
    return {
        name: file
        for name, file in assets.pictures.items()
        if name.startswith("picture-")
        and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", html)
    }


def owner_named(call: ToolCall, quote: str | None, numbers: set[int]) -> bool:
    """Whether `quote` is the shop owner's latest message, word for word, and names every
    library picture in `numbers`."""
    if not quote or (message := asked_changes.owner_message_for(call)) is None:
        return False
    if quote.strip() != message.text.strip():
        return False
    words = " ".join(quote.casefold().replace("’", "'").split())
    # Only an ask to show them: "don't put photo 4 on the end card" names photo 4 too.
    if not _SHOW.search(words) or _NOT.search(words):
        return False
    named = {
        int(number)
        for listed in _NAMED_PICTURES.findall(words)
        for number in re.findall(r"\d+", listed)
    }
    return numbers <= named


def words_page_refusal(
    call: ToolCall, job: Job, html: str, assets: ad_words.Assets, quote: str | None
) -> str | None:
    """Why the words page `html` can't be drawn, or None. Pictures not checked yet are
    checked now."""
    shown = shown_on_the_page(html, assets)
    if not shown:
        return None
    verdicts = on_screen_check.verdicts_for_files(job, shown.values())
    failing = {
        name: verdicts[file].reason
        for name, file in shown.items()
        if file in verdicts and not verdicts[file].passes
    }
    if not failing:
        return None
    numbers = {_number(name) for name in failing}
    if owner_named(call, quote, numbers):
        notices.post_notice(
            job,
            notices.ON_SCREEN_OWNER_OVERRIDE,
            f"The words page shows {', '.join(failing)}, which failed the on-screen check, "
            "because the shop owner asked for it.",
            Message.Level.INFO,
        )
        return None
    named = " ".join(f"{name}: {reason}" for name, reason in failing.items())
    # Only pictures already checked are offered: the hint must not pay for more checks.
    passed = set(
        job.product.library.filter(on_screen=on_screen_check.PASSES).values_list("file", flat=True)
    )
    passing = [
        name
        for name, file in assets.pictures.items()
        if name.startswith("picture-") and name not in failing and file in passed
    ]
    instead = (
        f"Show one that passed instead: {', '.join(passing)}."
        if passing
        else "No library picture has passed. Make a clean product picture with make_picture, "
        "using the photo as a reference, and show that."
    )
    reason = (
        f"these pictures failed the on-screen check and can't be shown: {named} {instead} "
        "They can still be references for drawing."
    )
    notices.post_notice(
        job, notices.ON_SCREEN_REFUSED, f"write_words_page: {reason}", Message.Level.INFO
    )
    return reason


def shop_photo_refusal(
    call: ToolCall, item: library.LibraryEntry, quote: str | None, scene: Scene
) -> str | None:
    """Why `item` can't be `scene`'s starting picture as it is, or None. The shop owner's own
    ask to start the scene with it lets it through (shop_photo_detail.owner_asked_for_shot)."""
    job = scene.job
    verdict = on_screen_check.verdicts_for_files(job, [item.file]).get(item.file)
    if verdict is None or verdict.passes:
        return None
    if shop_photo_detail.owner_asked_for_shot(call, scene, item.number, quote):
        notices.post_notice(
            job,
            notices.ON_SCREEN_OWNER_OVERRIDE,
            f"Scene {scene.number} starts from library photo {item.number}, which failed the "
            "on-screen check, because the shop owner asked for it.",
            Message.Level.INFO,
            scene=scene.number,
        )
        return None
    other = next(
        (
            candidate.number
            for candidate in library.library_of(job)
            if candidate.number != item.number
            and candidate.on_screen == on_screen_check.PASSES
            and candidate.option in ("", item.option)
            and isinstance(candidate.source, library.PagePhoto | library.OwnerPhoto)
        ),
        None,
    )
    reason = (
        f"Library photo {item.number} failed the on-screen check: {verdict.reason} Use "
        "draw_scene_picture with it as a reference."
        + (f" Library photo {other} passed." if other is not None else "")
    )
    notices.post_notice(
        job,
        notices.ON_SCREEN_REFUSED,
        f"use_shop_photo, scene {scene.number}: {reason}",
        Message.Level.INFO,
        scene=scene.number,
    )
    return reason


def _number(name: str) -> int:
    return int(name.removeprefix("picture-").partition(".")[0])
