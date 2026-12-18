"""Report failed on-screen checks on the words page and count their use in scene starts."""

from collections.abc import Mapping

from django.db import transaction

from chat.models import Message
from gateway.types import NotSetUp, RefusedForMoney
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
    status, reason = item.on_screen, item.on_screen_note
    if not status:
        with transaction.atomic():
            row = (
                scene.job.product.library.select_for_update()
                .filter(number=item.number, file=item.file)
                .first()
            )
            if row is None:
                return
            status, reason = row.on_screen, row.on_screen_note
            if not status:
                try:
                    verdict = on_screen_check.check(scene.job, row)
                except (NotSetUp, RefusedForMoney) as error:
                    notices.post_notice(
                        scene.job.product,
                        notices.ON_SCREEN_CHECK_FAILED,
                        f"Library item {item.number}'s on-screen check failed ({error}). "
                        "The scene started from the picture.",
                        Message.Level.PROBLEM,
                    )
                    return
                if verdict is None:
                    return
                status = on_screen_check.PASSES if verdict.passes else on_screen_check.FAILS
                reason = verdict.reason
    if status != on_screen_check.FAILS:
        return
    notices.post_notice(
        scene.job,
        notices.ON_SCREEN_FAILED_STARTS_SHOT,
        f"Scene {scene.number} starts from library picture {item.number}, which failed the "
        f"on-screen check: {reason}",
        Message.Level.INFO,
        scene=scene.number,
    )
