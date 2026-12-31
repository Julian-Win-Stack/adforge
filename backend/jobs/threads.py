"""Work run in a thread of its own."""

import os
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
# Work on a page's pictures in memory (decoding and measuring them), this many at once: enough
# to use a machine's cores without holding a whole page of large decoded pictures at a time.
PICTURE_WORK_CONCURRENCY = 4


class BackgroundPool:
    """Threads for work nobody waits for. Unlike a plain executor's, its work is finished by a
    Celery process that ends (`finish_background_work`), and it still runs in a process forked
    after it was used: a fork copies the executor without its threads, so a copy takes work and
    never does it. `resumable` work can be cut short: a check, or the next use, carries it on."""

    def __init__(self, max_workers: int, name: str, *, resumable: bool) -> None:
        self.resumable = resumable
        self._max_workers = max_workers
        self._name = name
        self._start_empty()
        os.register_at_fork(after_in_child=self._start_empty)
        _background_pools.append(self)

    def _start_empty(self) -> None:
        self._threads = ThreadPoolExecutor(self._max_workers, thread_name_prefix=self._name)

    def submit(self, work: Callable[..., object], *args: Any) -> Future[object]:
        """Raises RuntimeError once the process is ending."""
        return self._threads.submit(work, *args)

    def finish(self) -> None:
        """Take no more work, and wait for what was taken."""
        self._threads.shutdown(wait=True)


_background_pools: list[BackgroundPool] = []


def finish_background_work(*, recycled: bool) -> None:
    """Wait for this process's background work before it ends. A process that is only `recycled`
    may already have been given one more task, which waits as long as this does, so it waits
    just for the work that can't be resumed."""
    for pool in _background_pools:
        if not (recycled and pool.resumable):
            pool.finish()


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
