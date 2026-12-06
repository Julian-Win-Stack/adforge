"""A library picture that failed the on-screen check, shown by the Producer as itself: on the
words page (and so the end card) it is drawn and the answer says so; as a clip's starting
picture it is refused unless the shop owner asked for it (jobs.on_screen_check)."""

import re

from chat.models import Message
from jobs import ad_words, library, notices, on_screen_check
from jobs.models import Job, Scene

from . import shop_photo_detail
from .models import ToolCall


def shown_on_the_page(html: str, assets: ad_words.Assets) -> dict[str, str]:
    """The library pictures, by name, that `html` shows: every named picture it refers to,
    in an <img> or in CSS. The shop logo is no library picture."""
    return {
        name: file
        for name, file in assets.pictures.items()
        if name.startswith("picture-")
        and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", html)
    }


def words_page_failed_note(job: Job, html: str, assets: ad_words.Assets) -> str | None:
    """The answer's line naming the library pictures the words page `html` shows though they
    failed the on-screen check, or None. Pictures not checked yet are checked now."""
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
    named = " ".join(f"{name}: {reason}" for name, reason in failing.items())
    note = f"Drawn, though these pictures failed the on-screen check: {named}"
    notices.post_notice(
        job, notices.ON_SCREEN_REFUSED, f"write_words_page: {note}", Message.Level.INFO
    )
    return note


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
