"""Work run in a thread of its own."""

from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from typing import Any

from django.db import connection

from gateway.gateway import text_step

# A page's Face-note and label calls, this many at once: a page of 12 photos or fewer is asked
# about in one go. Both run on the vision deployment, whose tokens-a-minute limit
# (docs/rate-limits.md) is far above a page's burst.
PAGE_PHOTO_CONCURRENCY = 12
# Work on a page's pictures in memory (decoding and measuring them), this many at once: enough
# to use a machine's cores without holding a whole page of large decoded pictures at a time.
PICTURE_WORK_CONCURRENCY = 4


def closing_its_connection[Out](work: Callable[..., Out], *args: Any) -> Out:
    """Run `work` in a thread of its own, then close the database connection the thread
    opened."""
    try:
        return work(*args)
    finally:
        connection.close()


@contextmanager
def page_photo_answers[Photo, Out](
    work: Callable[[Photo], Out], photos: Sequence[Photo], *, at_once: int = PAGE_PHOTO_CONCURRENCY
) -> Iterator[Iterator[Out]]:
    """Ask independently about a page's photos, `at_once` at a time, then give the answers in
    photo order."""

    def answer(photo: Photo) -> Out:
        # A safety refusal belongs to this photo, even while the other calls share its tool.
        with text_step():
            return work(photo)

    if len(photos) < 2 or connection.in_atomic_block:
        # A caller holding an open transaction needs its own connection to see its writes.
        yield map(answer, photos)
        return
    with ThreadPoolExecutor(max_workers=at_once) as pool:
        asked = [
            pool.submit(copy_context().run, closing_its_connection, answer, photo)
            for photo in photos
        ]
        yield (each.result() for each in asked)
