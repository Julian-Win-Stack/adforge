"""Report a library picture that failed the on-screen check when the words page draws it,
and note a real picture that failed it and still starts a shot. A real picture is never
refused as a starting picture for how it looks (spec #1806); the check's reason is a fact on
its library line (jobs.library_items.not_for_on_screen_use).
"""

from collections.abc import Mapping

from chat.models import Message
from jobs import library, notices, on_screen_check
from jobs.models import Job, Scene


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


def note_failed_start(job: Job, item: library.LibraryEntry, scene: Scene) -> None:
    """Record, for the count, a starting picture made from a real picture that failed the
    on-screen check. The picture is never refused for how it looks (spec #1806): the check's
    reason reaches the Producer as a fact on the picture's library line."""
    verdict = on_screen_check.verdicts_for_files(job, [item.file]).get(item.file)
    if verdict is None or verdict.passes:
        return
    notices.post_notice(
        job,
        notices.ON_SCREEN_FAILED_STARTS_SHOT,
        f"Scene {scene.number} starts from library picture {item.number}, which failed the "
        f"on-screen check: {verdict.reason}",
        Message.Level.INFO,
        scene=scene.number,
    )
