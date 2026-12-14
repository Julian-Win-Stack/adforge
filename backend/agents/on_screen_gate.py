"""Report a library picture that failed the on-screen check when the words page draws it
(jobs.on_screen_check). A shop photo in use_shop_photo is never refused for it: its finding is
told (spec #1688 part 6.6, new_place_photo.on_screen_line).
"""

from collections.abc import Mapping

from jobs import on_screen_check
from jobs.models import Job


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
