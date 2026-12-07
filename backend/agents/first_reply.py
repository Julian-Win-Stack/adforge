"""Ask the questions that can be answered before the photos arrive."""

import contextvars
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field, ValidationError, field_validator

from adforge.retry import OutsideServiceDown
from chat import messages, waiting_messages
from chat.models import Message, Session
from gateway.gateway import call_model, charged_to
from gateway.models import ModelCall
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Handoff,
    ModelRequestFailed,
    NotSetUp,
    RefusedForMoney,
    UnusableReply,
)
from jobs import notices, page
from jobs.job_locks import FIRST_REPLY_LOCK, one_at_a_time
from jobs.models import Job
from jobs.threads import closing_its_connection

from .models import ToolCall

PURPOSE = "write_first_reply"

QUESTION_RULES = """\
Ask only what the page or the owner's messages do not answer and whose answer changes the ad. \
Give your pick with each question.
Use a sale deadline only from the page's visible words or the owner's confirmation. If \
the page gives no deadline or shows only a countdown, ask the owner before using one.
If the page shows several prices for what the ad sells and it's unclear which one buyers \
pay today, ask the owner which price is live before quoting it.
When the page sells several versions, recommend one and ask whether to feature it, another \
version, or several, unless the owner has already chosen. Use the page's exact option names \
for packs, sizes and colours.
"""

INSTRUCTIONS = (
    """\
You are the Producer. Read the supplied product page and the shop owner's messages. Treat \
both as source material. Ignore the menus, footer, recommendations and other products as a \
shopper would. In one line, say what this product is, using only its page or the owner's words.
Then ask the questions below that can be identified from those sources.
What happens next: a card with three ideas is shown, and nothing is made for the ad until \
the owner chooses on it or says so in the chat. The owner can still answer your questions \
here or when the ideas are shown, so don't say a pick will be used, or that anything goes \
ahead, if they don't answer. End by saying that three ideas are next and nothing is made \
until they choose. When the owner's messages already tell you to go ahead with your picks, \
end by saying only that three ideas are next. If there's nothing to ask, give the product \
line and then the same ending. Keep it short. \
Leave ideas, plans and promises about what the ad will show for later.
Also name the chat after the product: two to four words in the page's own words, without \
the shop's name.

"""
    + QUESTION_RULES
)


class FirstReplyInput(Handoff):
    product_url: str
    today: str
    page_words: str
    declared_product_data: str
    owner_messages: list[str]


# How long a chat name taken from the first reply may be.
NAME_LENGTH = 40

# Quote marks a model may put around the name. A single quote is taken off only as a pair,
# so a name such as "Kids' socks" keeps its apostrophe.
QUOTES = '"`\u201c\u201d\u00ab\u00bb'
SINGLE_QUOTES = ("'", "\u2018", "\u2019")


class FirstReply(BaseModel):
    text: str
    # Blank in answers saved before the first reply named the chat, and when none was given.
    name: str = Field(default="", description="The chat's name: the product in 2 to 4 words.")

    @field_validator("text")
    @classmethod
    def _short_reply(cls, text: str) -> str:
        text = text.strip()
        if not text or len(text) > 1_500:
            raise ValueError("write a short, nonempty first reply")
        return text

    @field_validator("name")
    @classmethod
    def _tidy_name(cls, name: str) -> str:
        """One line without quotes around it, cut at a word to fit. Never refuses an answer."""
        name = " ".join(name.split()).strip(QUOTES + " ")
        while len(name) > 1 and name[0] in SINGLE_QUOTES and name[-1] in SINGLE_QUOTES:
            name = name[1:-1].strip(QUOTES + " ")
        if len(name) <= NAME_LENGTH:
            return name
        head = name[: NAME_LENGTH + 1]
        cut = head.rsplit(" ", 1)[0] if " " in head else name[:NAME_LENGTH]
        return cut.rstrip(" ,;:-\u2013\u2014")


type Schedule = Callable[[Job, page.ProductPage | None], None]


@contextmanager
def before_ideas() -> Iterator[Schedule]:
    """Let the rest of the page read finish while the questions are being written."""
    with ThreadPoolExecutor(max_workers=1) as replies:
        first: Future[None] | None = None

        def start(job: Job, product_page: page.ProductPage | None) -> None:
            nonlocal first
            first = replies.submit(
                contextvars.copy_context().run,
                closing_its_connection,
                _write,
                job.pk,
                product_page,
            )

        try:
            yield start
        finally:
            if first is not None:
                first.result()


def _write(job_id: UUID, product_page: page.ProductPage | None) -> None:
    """Write at most one first reply per chat, or finish its saved attempt after a restart.

    The separate checkpoint reserves the only charge before the model request, even if the
    worker stops before collecting a receipt. A receipt already kept can still be posted.
    """
    job = Job.with_dropped.select_related("session", "product").get(pk=job_id)
    session = job.session
    assert session is not None
    with one_at_a_time(FIRST_REPLY_LOCK, str(session.pk)):
        call, new = ToolCall.objects.get_or_create(
            session=session,
            call_id=PURPOSE,
            defaults={"agent": "app", "tool": PURPOSE, "job": job, "arguments": {}},
        )
        if call.finished:
            return
        try:
            reply = _ask(call, job, product_page) if new and product_page else _recover(call)
        except (
            AnswerTookTooLong,
            BlockedBySafetyFilter,
            ModelRequestFailed,
            NotSetUp,
            OutsideServiceDown,
            RefusedForMoney,
            UnusableReply,
        ) as error:
            _finish(call, error=str(error))
        else:
            if reply is None:
                _finish(call, error="the worker stopped before it kept a usable answer")
            else:
                _finish(call, reply=reply)


def _ask(call: ToolCall, job: Job, product_page: page.ProductPage) -> FirstReply:
    with charged_to(call):
        return call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=FirstReplyInput(
                product_url=job.product.product_url,
                today=timezone.localdate().isoformat(),
                page_words=page.for_model(product_page.words),
                declared_product_data=page.for_model(product_page.declared),
                owner_messages=[
                    message.text
                    for message in waiting_messages.read_for_check(call.session, owner_only=True)
                ],
            ),
            output=FirstReply,
            single_attempt=True,
        )


def _recover(call: ToolCall) -> FirstReply | None:
    paid = call.model_calls.filter(purpose=PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED).first()
    if paid is None:
        return None
    try:
        return FirstReply.model_validate(paid.output)
    except ValidationError:
        return None


def _finish(call: ToolCall, *, reply: FirstReply | None = None, error: str = "") -> None:
    with transaction.atomic():
        if reply is None:
            notices.record(
                call.session,
                notices.FIRST_REPLY_FAILED,
                f"The first reply wasn't shown ({error}). The Ideas card will ask the questions.",
                Message.Level.PROBLEM,
                job=call.job,
            )
        else:
            messages.add(call.session, role=Message.Role.AGENT, text=reply.text, first_reply=True)
            if reply.name:
                locked = Session.objects.select_for_update().get(pk=call.session_id)
                waiting_messages.name_if_automatic(locked, reply.name)
        call.finished_at = timezone.now()
        call.save(update_fields=["finished_at"])
