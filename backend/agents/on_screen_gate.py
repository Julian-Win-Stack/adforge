"""Report failed on-screen checks on the words page and count their use in scene starts."""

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


def note_failed_start(scene: Scene, item: library.LibraryEntry) -> None:
    """Count an accepted scene start using a library picture that failed the check."""
    if item.on_screen != on_screen_check.FAILS:
        return
    notices.post_notice(
        scene.job,
        notices.ON_SCREEN_FAILED_STARTS_SHOT,
        f"Scene {scene.number} starts from library picture {item.number}, which failed the "
        f"on-screen check: {item.on_screen_note}",
        Message.Level.INFO,
        scene=scene.number,
    )
