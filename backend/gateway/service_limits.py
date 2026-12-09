"""A shared line for outside calls, across worker processes and ads.

Postgres holds the pace and arbitrates admission. Concurrency slots are session advisory
locks: closing a worker's connection, including on process death, returns its slots.
"""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from django.conf import settings
from django.db import connection

from adforge import monitoring
from chat.models import Message
from jobs import notices
from jobs.models import Job

from .models import ServicePace

type Service = Literal["openai_pictures", "firecrawl", "elevenlabs", "video_watcher"]

# Two-key advisory locks occupy a namespace separate from existing single-key locks.
_KEYS: dict[Service, int] = {
    "openai_pictures": 61901,
    "firecrawl": 61902,
    "elevenlabs": 61903,
    "video_watcher": 61904,
}
# Held shared, from a read's start until its call is in, by each call that someone waits on
# first, such as the page text a chat's first questions are written from.
_FIRST_ANSWER_KEYS: dict[Service, int] = {service: key + 10 for service, key in _KEYS.items()}
_job: ContextVar[Job | None] = ContextVar("outside_call_job", default=None)


@dataclass
class _Turn:
    """A call's place in an ordered group: the calls before it are in once every `after` is
    set, and it sets `admitted` once it is in. A `first_answer` call may go ahead of the
    calls before it when at most one slot is free, and is marked waiting in Postgres while
    it is not in. A `yields` call leaves the last free slot to any first-answer call still
    to start: `yields_to` in its own group, or one marked waiting by any worker."""

    service: Service
    after: tuple[threading.Event, ...]
    admitted: threading.Event
    first_answer: bool = False
    yields: bool = False
    yields_to: threading.Event | None = None
    marked_waiting: bool = False

    def stop_waiting(self) -> None:
        if self.marked_waiting:
            self.marked_waiting = False
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_unlock_shared(%s, 0)", [_FIRST_ANSWER_KEYS[self.service]]
                )


_turn: ContextVar[_Turn | None] = ContextVar("outside_call_turn", default=None)


@contextmanager
def for_job(job: Job) -> Iterator[None]:
    """Carry a page read's job into the threads making its outside calls."""
    token = _job.set(job)
    try:
        yield
    finally:
        _job.reset(token)


@contextmanager
def in_turn(
    service: Service,
    after: threading.Event | tuple[threading.Event, ...] | None,
    admitted: threading.Event,
    *,
    first_answer: bool = False,
    yields: bool = False,
    yields_to: threading.Event | None = None,
) -> Iterator[None]:
    """Enter `service`'s line only once every `after` is set, and set `admitted` once in, so
    a group of calls starts in the order the caller chains them. `admitted` is set on leaving
    too, so a call that ends before it entered holds up no one.

    A `first_answer` call is one someone waits on first: when at most one slot is free it
    may go before the calls it is chained after, and a `yields` call never takes the last
    free slot while it, `yields_to` or any worker's first-answer call is still to start."""
    if after is None:
        after = ()
    elif isinstance(after, threading.Event):
        after = (after,)
    turn = _Turn(service, after, admitted, first_answer, yields, yields_to)
    if first_answer:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock_shared(%s, 0)", [_FIRST_ANSWER_KEYS[service]])
        turn.marked_waiting = True
    token = _turn.set(turn)
    try:
        yield
    finally:
        _turn.reset(token)
        try:
            turn.stop_waiting()
        finally:
            admitted.set()


@contextmanager
def slot(service: Service, *, job: Job | None = None) -> Iterator[None]:
    """Wait for this account's pace and a free slot; release the slot after the call.

    Each retry must enter anew. Waiting raises no service error and spends no retry.
    """
    rate: float | None = None
    concurrency: int | None = None
    if service == "openai_pictures":
        rate = settings.OPENAI_PICTURES_PER_MINUTE
    elif service == "firecrawl":
        rate = settings.FIRECRAWL_REQUESTS_PER_MINUTE
        concurrency = settings.FIRECRAWL_CONCURRENCY
    elif service == "elevenlabs":
        concurrency = settings.ELEVENLABS_TRANSCRIPTION_CONCURRENCY
    else:
        concurrency = settings.WATCH_VIDEO_CONCURRENCY
    if (rate is not None and rate <= 0) or (concurrency is not None and concurrency <= 0):
        raise ValueError(f"{service} limits must be positive")

    turn = _turn.get()
    if turn is None or turn.service != service:
        turn = None
    started = time.monotonic()
    notified = False
    while True:
        if not notified and time.monotonic() - started >= settings.SERVICE_LIMIT_NOTICE_SECONDS:
            _say_waiting(service, job or _job.get(), time.monotonic() - started)
            notified = True
        if _may_try(turn, service, concurrency):
            held = _admit(service, rate, concurrency, yields=_yields(turn))
            if held is not None:
                break
        time.sleep(0.05)
    if turn is not None:
        turn.stop_waiting()
        turn.admitted.set()
    try:
        yield
    finally:
        if held:
            _unlock(_KEYS[service], held)


def _may_try(turn: _Turn | None, service: Service, concurrency: int | None) -> bool:
    """Whether a call may try to enter now: once the calls before it are in, or, for a
    first-answer call, as soon as at most one slot is free."""
    if turn is None or all(event.is_set() for event in turn.after):
        return True
    return turn.first_answer and concurrency is not None and _free(service, concurrency) <= 1


def _yields(turn: _Turn | None) -> Callable[[], bool] | None:
    """For a call that yields, whether a first-answer call is still to start."""
    if turn is None or not turn.yields:
        return None
    own = turn.yields_to

    def first_answer_pending() -> bool:
        if own is not None and not own.is_set():
            return True
        with connection.cursor() as cursor:
            cursor.execute(
                f"{_HELD_LOCKS} AND objid = 0 AND mode = 'ShareLock'",
                [_FIRST_ANSWER_KEYS[turn.service]],
            )
            return bool(cursor.fetchone()[0])

    return first_answer_pending


# Session advisory locks with two keys held in this database, by any connection.
_HELD_LOCKS = """SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted
AND objsubid = 2 AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
AND classid = %s::oid"""


def _free(service: Service, concurrency: int) -> int:
    with connection.cursor() as cursor:
        cursor.execute(f"{_HELD_LOCKS} AND objid BETWEEN 1 AND %s", [_KEYS[service], concurrency])
        return concurrency - int(cursor.fetchone()[0])


def _admit(
    service: Service,
    rate: float | None,
    concurrency: int | None,
    *,
    yields: Callable[[], bool] | None = None,
) -> int | None:
    """Atomically check the pace and take a concurrency slot; None means wait. A call that
    `yields` waits instead of taking the last free slot while a first-answer call is still to
    start."""
    key = _KEYS[service]
    if not _lock(key, 0):
        return None
    held = 0
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            now = cursor.fetchone()[0]
        pace = None
        if rate is not None:
            pace, _ = ServicePace.objects.get_or_create(service=service)
            if pace.next_start is not None and pace.next_start > now:
                return None
        if (
            concurrency is not None
            and yields is not None
            and _free(service, concurrency) <= 1
            and yields()
        ):
            return None
        if concurrency is not None:
            held = next((n for n in range(1, concurrency + 1) if _lock(key, n)), 0)
            if not held:
                return None
        try:
            if pace is not None and rate is not None:
                pace.next_start = now + timedelta(seconds=60 / rate)
                pace.save(update_fields=["next_start"])
        except BaseException:
            if held:
                _unlock(key, held)
            raise
        return held
    finally:
        _unlock(key, 0)


def _lock(key: int, number: int) -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [key, number])
        return bool(cursor.fetchone()[0])


def _unlock(key: int, number: int) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [key, number])


def _say_waiting(service: Service, job: Job | None, seconds: float) -> None:
    text = f"{service} has waited {seconds:.0f}s for room under its account limit; still waiting."
    if job is not None:
        notices.post_notice(job, notices.SERVICE_LIMIT_WAIT, text, Message.Level.PROBLEM)
    else:
        monitoring.failed(notices.SERVICE_LIMIT_WAIT.name, text)
