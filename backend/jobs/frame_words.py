"""Burned-in caption words on a video frame (spec #1806 piece 4).

Stand-in for the seam piece 1 reads: no frame is known to have words yet."""

from .library import LibraryEntry
from .models import Job


class WordsRemain(Exception):
    """The words could not be erased from the part of the frame a shot uses."""


def note(item: LibraryEntry) -> str:
    """The words fact for `item`'s line in the real-picture list, "" when none."""
    return ""


def ready_file(job: Job, item: LibraryEntry, used_box: object) -> str:
    """The file to use for the part of `item` a shot uses."""
    return item.file
