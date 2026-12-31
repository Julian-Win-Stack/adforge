"""A product page being read while the shop owner writes. Reading a page takes a minute or more,
and before the first Ideas card the owner's message is answered at once, not after it. So the
read runs on its own thread: when the owner writes, its call is answered that the page is still
being read, the Producer answers the owner, and a later call by the app (`follow_up`) hands the
page over once it is read.

A read belongs to the Producer copy that started it. Once that copy lets go of the chat, as when
the app opened another chat in its place, the read stops before its next paid step
(`stop_if_let_go`), and is started again if the owner comes back."""

import contextvars
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from django.conf import settings
from django.db import connection

from chat.models import Message, Session
from jobs import page
from jobs.models import Product

from .loop import Refused, ToolResult
from .models import AUTOMATIC_PAGE_CALL, STILL_READING, ToolCall

READ_PAGE = "read_page"
NOT_READ_YET = (
    "The page is still being read, because the shop owner wrote meanwhile. Answer what they "
    "wrote now, in a line or two. The app gives you the page as soon as it is read, so don't ask "
    "for it again, and don't plan or show ideas before it is here."
)


class LetGo(Exception):
    """The Producer copy that started the read no longer holds the chat."""


@dataclass
class _Reading:
    link: str
    copy: UUID | None
    done: threading.Event = field(default_factory=threading.Event)
    told: str | ToolResult = ""
    error: BaseException | None = None


# The reads running in this worker, by chat.
_running: dict[UUID, _Reading] = {}
_lock = threading.Lock()

# The chat and the copy the read on this thread belongs to.
_read_of: contextvars.ContextVar[tuple[UUID, UUID | None] | None] = contextvars.ContextVar(
    "read_of", default=None
)


def unless_the_owner_writes(
    call: ToolCall, link: str, read: Callable[[], str | ToolResult]
) -> str | ToolResult:
    """What `read` tells, or NOT_READ_YET once the shop owner writes while it runs. A read of
    this chat already running is waited for instead. Inside a transaction a thread can't see
    what isn't committed yet, so there it runs on this thread."""
    if connection.in_atomic_block:
        return read()
    reading = _started(call, link, read)
    while not reading.done.wait(settings.CUT_POLL_SECONDS):
        if _owner_wrote(call):
            return _still_reading(call)
    with _lock:
        if _running.get(call.session_id) is reading:
            del _running[call.session_id]
    if isinstance(reading.error, LetGo):
        return _still_reading(call)
    if reading.error is not None:
        raise reading.error
    return reading.told


def _started(call: ToolCall, link: str, read: Callable[[], str | ToolResult]) -> _Reading:
    copy = _copy_of(call.session_id)
    _forget_left_chats()
    with _lock:
        reading = _running.get(call.session_id)
        if reading is not None and reading.copy == copy:
            if page.same_product(reading.link, link):
                return reading
            if not reading.done.is_set():
                raise Refused(
                    f"{reading.link} is still being read for this chat, and a chat is about one "
                    "product. Another product's page gets a chat of its own (open_product_chat), "
                    "or is joined to this one once this page is read."
                )
        reading = _Reading(link, copy)
        _running[call.session_id] = reading
    context = contextvars.copy_context()

    def work() -> None:
        _read_of.set((call.session_id, copy))
        reading.told = read()

    def working() -> None:
        try:
            context.run(work)
        except BaseException as error:  # Raised again on the waiting thread.
            reading.error = error
        finally:
            connection.close()
            reading.done.set()

    threading.Thread(target=working, daemon=True, name=f"page-{call.session_id}").start()
    return reading


def _forget_left_chats() -> None:
    """Drop the finished reads of chats their copy has let go of: nobody takes those pages."""
    with _lock:
        finished = {chat: read for chat, read in _running.items() if read.done.is_set()}
    copies = dict(Session.objects.filter(pk__in=finished).values_list("pk", "producer_copy"))
    with _lock:
        for chat, read in finished.items():
            if (chat not in copies or copies[chat] != read.copy) and _running.get(chat) is read:
                del _running[chat]


def _still_reading(call: ToolCall) -> str:
    call.asked_about = STILL_READING
    return NOT_READ_YET


def _copy_of(session_id: UUID) -> UUID | None:
    return Session.objects.values_list("producer_copy", flat=True).get(pk=session_id)


def _owner_wrote(call: ToolCall) -> bool:
    if call.read_up_to is None:  # A call from before this was kept: nothing says what is new.
        return False
    return call.session.messages.filter(
        role=Message.Role.USER, pasted_page=False, seq__gt=call.read_up_to
    ).exists()


def stop_if_let_go() -> None:
    """Stop the read running here once the copy that started it let go of the chat."""
    belongs = _read_of.get()
    if belongs is None:
        return
    session_id, copy = belongs
    if copy is not None and _copy_of(session_id) != copy:
        raise LetGo


def owed(session: Session) -> ToolCall | None:
    """The page read whose page the Producer is still to be given, if any."""
    newest = (
        session.tool_calls.filter(tool=READ_PAGE)
        .exclude(answer="cant")
        .order_by("created_at", "pk")
        .last()
    )
    if newest is None or newest.asked_about != STILL_READING or not newest.finished:
        return None
    # Its own later call found the page can't be read, and said so.
    failed_since = session.tool_calls.filter(
        tool=READ_PAGE, answer="cant", pk__gt=newest.pk, call_id__startswith=AUTOMATIC_PAGE_CALL
    )
    return None if failed_since.exists() else newest


def ready(session: Session) -> bool:
    """Whether the page still owed is read by now, so handing it over waits for nothing."""
    with _lock:
        reading = _running.get(session.pk)
    if reading is not None and reading.copy == session.producer_copy:
        return reading.done.is_set()
    return Product.objects.filter(session=session).exclude(page_html_key="").exists()


def follow_up(session: Session) -> ToolCall | None:
    """The app's call that hands over the page still owed, with the session row locked."""
    read = owed(session)
    if read is None:
        return None
    start = read.call_id
    if not start.startswith(AUTOMATIC_PAGE_CALL):
        start = f"{AUTOMATIC_PAGE_CALL}again_{read.pk}"
    root = start.split("_more_")[0]
    count = session.tool_calls.filter(call_id__startswith=f"{root}_more_").count()
    return ToolCall.objects.create(
        session=session,
        call_id=f"{root}_more_{count + 1}",
        agent="producer",
        tool=READ_PAGE,
        arguments=read.arguments,
        why="I’m taking the page the app has finished reading.",
        read_up_to=session.producer_read_up_to,
        job=read.job,
    )
