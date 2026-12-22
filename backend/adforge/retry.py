"""Automatic retries for calls to outside services: the product's shop, model providers."""

import random
import time
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from django.conf import settings


class OutsideServiceDown(Exception):
    """An outside service is down or errored in a way that may pass if we try again. When the
    service says how long to wait first, `retry_after` holds its seconds."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


# Whether the attempt running now is with_retries' first, with another after it should the
# service be down.
_first_of_several: ContextVar[bool] = ContextVar("first_of_several", default=False)


def first_of_several_tries() -> bool:
    """Whether the try running now is the first, and is tried again if it fails as
    OutsideServiceDown: a caller can give up sooner on one stalled ask, knowing it is asked
    again, while a service that is slow every time still gets its full time after."""
    return _first_of_several.get()


def with_retries[T](
    attempt: Callable[[], T],
    *,
    delays: Sequence[float] | None = None,
    longest_wait: float | None = None,
) -> T:
    """Run `attempt`, trying again while it raises OutsideServiceDown, as a polite client
    does: after each of `delays` (default RETRY_DELAYS_SECONDS) in turn, each with up to
    RETRY_JITTER_SHARE of it added at random, so calls turned away together don't all come
    back at once; or after as long as the service said to wait, when that is longer, though
    never longer than `longest_wait` (default LONGEST_RETRY_WAIT_SECONDS). Any other error is
    not worth retrying and goes straight up."""
    if delays is None:
        delays = settings.RETRY_DELAYS_SECONDS
    if longest_wait is None:
        longest_wait = settings.LONGEST_RETRY_WAIT_SECONDS
    for tried, delay in enumerate(delays):
        first = _first_of_several.set(tried == 0)
        try:
            return attempt()
        except OutsideServiceDown as down:
            if down.retry_after is not None:
                _sleep(min(max(delay, down.retry_after), longest_wait))
            else:
                _sleep(delay * (1 + random.uniform(0, settings.RETRY_JITTER_SHARE)))
        finally:
            _first_of_several.reset(first)
    last = _first_of_several.set(False)
    try:
        return attempt()
    finally:
        _first_of_several.reset(last)


def retry_after(headers: Mapping[str, str]) -> float | None:
    """How many seconds a service's answer says to wait before asking again, by its
    Retry-After header, in seconds or as a date; None when it doesn't say."""
    said = headers.get("retry-after")
    if not said:
        return None
    try:
        return max(float(said), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(said)
    except TypeError, ValueError:
        return None
    # A date with no zone ("-0000") is in GMT, as every HTTP date is.
    when = when if when.tzinfo else when.replace(tzinfo=UTC)
    return max((when - datetime.now(UTC)).total_seconds(), 0.0)
