"""Work run in a thread of its own."""

from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from typing import Any

from django.db import connection

from gateway.gateway import text_step

# A page's Face-note and label calls, this many at once: a page of 12 photos or fewer is asked
# about in one go. Both run on the vision deployment, whose tokens-a-minute limit
# (docs/rate-limits.md) is far above a page's burst.
PAGE_PHOTO_CONCURRENCY = 12


def closing_its_connection[Out](work: Callable[..., Out], *args: Any) -> Out:
    """Run `work` in a thread of its own, then close the database connection the thread
    opened."""
    try:
        return work(*args)
    finally:
        connection.close()


def each_in_its_thread[T, R](at_once: int, work: Callable[[T], R], items: Sequence[T]) -> list[R]:
    """`work` on each of `items`, `at_once` at a time, in order: each in a thread of its own
    with this one's context (so a gateway call is charged and paused as here) and its own
    database connection, closed after."""
    with ThreadPoolExecutor(at_once) as pool:
        return [each.result() for each in submit_in_threads(pool, work, items)]


def submit_in_threads[T, R](
    pool: ThreadPoolExecutor, work: Callable[[T], R], items: Sequence[T]
) -> list[Future[R]]:
    """Give each item its own context and database connection on the caller's pool."""
    return [pool.submit(copy_context().run, closing_its_connection, work, item) for item in items]


@contextmanager
def page_photo_answers[Photo, Out](
    work: Callable[[Photo], Out], photos: Sequence[Photo]
) -> Iterator[Iterator[Out]]:
    """Ask independently about a page's photos, then give the answers in photo order."""

    def answer(photo: Photo) -> Out:
        # A safety refusal belongs to this photo, even while the other calls share its tool.
        with text_step():
            return work(photo)

    if len(photos) < 2 or connection.in_atomic_block:
        # A caller holding an open transaction needs its own connection to see its writes.
        yield map(answer, photos)
        return
    with ThreadPoolExecutor(max_workers=PAGE_PHOTO_CONCURRENCY) as pool:
        asked = [
            pool.submit(copy_context().run, closing_its_connection, answer, photo)
            for photo in photos
        ]
        yield (each.result() for each in asked)
