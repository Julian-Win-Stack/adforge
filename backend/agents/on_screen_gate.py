"""Report a library picture that failed the on-screen check when the words page draws it.
A failed picture can start a clip only when the shop owner specifically asks for it
(jobs.on_screen_check).
"""

from collections.abc import Mapping

from chat.models import Message
from jobs import library, notices, on_screen_check
from jobs.models import Job, Scene

from . import shop_photo_detail
from .models import ToolCall


def words_page_failed_note(job: Job, shown: Mapping[str, str]) -> str | None:
    """Report failing library references, checking any that are still unchecked."""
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
    return f"Drawn, though these pictures failed the on-screen check: {named}"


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
