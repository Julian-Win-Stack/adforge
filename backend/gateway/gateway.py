"""The one place every model call goes through.

It checks the handoff before anything is spent, retries when the provider is down, and
records every attempt: what was called, what it cost, how long it took, whether it worked,
and the one-sentence judgement."""

import copy
import dataclasses
import hashlib
import io
import json
import logging
import re
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import cache, lru_cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

import PIL.ExifTags
import PIL.Image
import PIL.ImageOps
from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from pydantic import BaseModel

from adforge import file_store, tracing
from adforge.retry import OutsideServiceDown, with_retries
from gateway import service_limits

from . import call_observer, catalog
from .models import ModelCall, SystemPrompt
from .types import (
    EDITING_FOR,
    FREE_EXAMPLE_PICTURES,
    OPENAI_COMPACTION,
    TRANSCRIBING_FOR,
    AgentProvider,
    AnswerBrokeItsRules,
    BlockedBySafetyFilter,
    BrollClipHandoff,
    BrollClipProvider,
    ClipCollectHandoff,
    ClipCollector,
    ClipFailed,
    CompactingProvider,
    CompactionNeedsPictureRoom,
    CompactionRefused,
    FaceSwapFailed,
    FaceSwapHandoff,
    FaceSwapper,
    GptProducerSettings,
    Handoff,
    Happened,
    Image,
    Judgement,
    LoadedImage,
    LoadedPiece,
    ModelProvider,
    ModelReply,
    ModelRequest,
    ModelRequestFailed,
    MusicHandoff,
    MusicProvider,
    MusicRequestFailed,
    Picture,
    PictureEditHandoff,
    PictureModelFailed,
    PictureModeration,
    PictureProvider,
    PictureQuality,
    PictureRelighter,
    PictureTimedOut,
    PortraitHandoff,
    ReferenceVideo,
    RefusedForMoney,
    RelightFailed,
    RelightHandoff,
    Summary,
    ToolInputSoFar,
    ToolRequest,
    ToolSpec,
    ToolUse,
    Transcription,
    TranscriptionHandoff,
    TranscriptionProvider,
    Turn,
    TurnHandoff,
    TurnReply,
    TurnRequest,
    UnusableReply,
    Word,
    compaction_picture_count,
    rules_broken,
    step_line_text,
)

if TYPE_CHECKING:
    from agents.models import ToolCall
    from chat.models import Session
    from jobs.models import Job

    from .anthropic_adapter import AnthropicProvider
    from .creatify_adapter import CreatifyProvider
    from .elevenlabs_adapter import ElevenLabsProvider
    from .fal_adapter import FalProvider
    from .openai_adapter import OpenAIProvider

logger = logging.getLogger(__name__)

_override: object | None = None
_CLAUDE_CACHE_WARM_SECONDS = 270
_GPT_CACHE_WARM_SECONDS = 25 * 60
_CACHE_MIN_READ_SHARE = 0.9

# The tool call whose work is running now. Every model call made meanwhile is recorded
# against it, so a tool call's cost is the sum of its model calls.
_running_tool: ContextVar[ToolCall | None] = ContextVar("running_tool", default=None)
_save_picture_intent: ContextVar[bool] = ContextVar("save_picture_intent", default=False)

# The purposes Azure refused in this step. Photo-dropping, sheet splitting, and remaking
# an answer must all keep using OpenAI, including after an intermediate probe succeeds.
_text_routes: ContextVar[set[str] | None] = ContextVar("text_routes", default=None)
AZURE_TEXT = "azure-openai"
_AZURE_PRODUCER_RETRY_DELAYS = (5.0, 20.0)
_AZURE_PICTURE_REFUSAL = "image processing blocked due to content policy violation"
_AZURE_INPUT_PICTURE_FLAG = "azure_input_picture_refused"


@contextmanager
def text_step(*, if_unset: bool = False) -> Iterator[None]:
    """Keep the fallback route for one tool's work or one agent turn, then start afresh."""
    if if_unset and _text_routes.get() is not None:
        yield
        return
    token = _text_routes.set(set())
    try:
        yield
    finally:
        _text_routes.reset(token)


# What a background step checks before each paid request that makes something: it raises
# to stop the step there (the shop owner's pause, agents/pause.py:stop_before_paid_work).
_before_paid_work: ContextVar[Callable[[str], None] | None] = ContextVar(
    "before_paid_work", default=None
)


@contextmanager
def checked_before_paid_work(check: Callable[[str], None]) -> Iterator[None]:
    """Inside this block, `check` runs before every paid request that draws, edits or films
    something, given the request's purpose, and may raise to stop the work before it. A
    request already sent is never stopped, nor a cheap look at something already made."""
    token = _before_paid_work.set(check)
    try:
        yield
    finally:
        _before_paid_work.reset(token)


def before_paying(purpose: str) -> None:
    """Run the check `checked_before_paid_work` set, if any, before a paid request."""
    check = _before_paid_work.get()
    if check is not None:
        check(purpose)


def running_tool() -> ToolCall | None:
    """The tool call whose work is running now, if any."""
    return _running_tool.get()


# Whether a model whose paid answer broke a rule of its output is told why and asked again:
# only inside a producer's tool call (`asking_again`).
_asks_again: ContextVar[bool] = ContextVar("asks_again", default=False)

# How many times a model is asked again, told why, when its answers keep breaking a rule of
# their output: once, but the planner twice, so it has 3 tries at a plan (Julian, Nov 6:
# AeroPress's plan broke the 30-character overlay rule twice in a row in round 12).
ASKS_AGAIN = 1


@contextmanager
def asking_again(on: bool) -> Iterator[None]:
    """Inside this block, a model whose whole, paid answer broke a rule of its output is told
    the rule and asked again when `on` (spec #247 point 8), and
    never when not, whatever the work that started this block asked: work started inside it
    says for itself."""
    token = _asks_again.set(on)
    try:
        yield
    finally:
        _asks_again.reset(token)


# What a model is told, after its instructions, when its last answer broke a rule of the
# answer's shape, so it is asked again.
ANSWER_AGAIN = (
    "Your last answer to this couldn't be used, because it broke a rule of the answer's "
    "shape: {error}. Answer again, keeping to every rule."
)


# The picture formats models can read. Anything else is refused before money is spent.
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
# The same formats, as a person would name them.
IMAGE_TYPE_NAMES = "PNG, JPEG, WebP or GIF"
# Every image goes to every model sharp, at the "high" detail the adapter asks for, so small
# print on a label, a thumbnail in a page screenshot or a shade of colour can be read. A
# bigger image is shrunk to fit this first: the model looks at no more than this anyway, and
# the request stays small. Never 512 px, never low: decided in #1 step 1.
MAX_IMAGE_SIDE = 2048


class UnreadableImage(ValueError):
    """An image models can't read: in another format, or not a picture at all."""


def _wait(seconds: float) -> None:
    time.sleep(seconds)


@cache
def _openai() -> OpenAIProvider:
    from .openai_adapter import OpenAIProvider

    return OpenAIProvider()


@cache
def _elevenlabs() -> ElevenLabsProvider:
    from .elevenlabs_adapter import ElevenLabsProvider

    return ElevenLabsProvider()


@cache
def _creatify() -> CreatifyProvider:
    from .creatify_adapter import CreatifyProvider

    return CreatifyProvider()


@cache
def _fal() -> FalProvider:
    from .fal_adapter import FalProvider

    return FalProvider()


def _provider() -> ModelProvider:
    return cast(ModelProvider, _override) if _override is not None else _openai()


def _pictures() -> PictureProvider:
    return cast(PictureProvider, _override) if _override is not None else _openai()


def _transcribers() -> TranscriptionProvider:
    return cast(TranscriptionProvider, _override) if _override is not None else _elevenlabs()


def _clips(model: str) -> ClipCollector:
    """The service that makes clips with `model`: talking clips and B-roll ones each have
    their own, so a clip is always waited for at the service it was asked of. A model the
    catalog names that no service here makes is a mistake, not the service's."""
    if _override is not None:
        return cast(ClipCollector, _override)
    return _CLIP_SERVICES[model]()


# Which service makes clips with which model. Each is made once and kept.
_CLIP_SERVICES: dict[str, Callable[[], ClipCollector]] = {
    "creatify/boreal-h3": _creatify,
}


def _music() -> MusicProvider:
    return cast(MusicProvider, _override) if _override is not None else _fal()


def _relighter() -> PictureRelighter:
    return cast(PictureRelighter, _override) if _override is not None else _fal()


@cache
def _replicate() -> FaceSwapper:
    from .replicate_adapter import ReplicateProvider

    return ReplicateProvider()


def _face_swapper() -> FaceSwapper:
    return cast(FaceSwapper, _override) if _override is not None else _replicate()


@cache
def _anthropic() -> AnthropicProvider:
    from .anthropic_adapter import AnthropicProvider

    return AnthropicProvider()


def _agents(model: str) -> AgentProvider:
    if _override is not None:
        return cast(AgentProvider, _override)
    return _anthropic() if model.startswith("claude-") else _openai()


def faked() -> bool:
    """A test's fake answers every model call, so no real key is needed."""
    return _override is not None


@contextmanager
def use_model(provider: object) -> Iterator[None]:
    """Send every model call to `provider` inside this block, whatever it is for, so a test
    never reaches a real service. Tests use it to swap in a fake."""
    global _override
    previous, _override = _override, provider
    try:
        yield
    finally:
        _override = previous


@contextmanager
def charged_to(tool_call: ToolCall | None, *, save_picture_intent: bool = False) -> Iterator[None]:
    """Record model calls against `tool_call`, or directly against their job and session."""
    token = _running_tool.set(tool_call)
    picture_intent = _save_picture_intent.set(save_picture_intent)
    try:
        with text_step():
            yield
    finally:
        _save_picture_intent.reset(picture_intent)
        _running_tool.reset(token)


def producer_model(session: Session, *, pin: bool = False) -> str:
    """Resolve the chat's Producer model. Only a Producer turn pins it for later turns."""
    if session.producer_model:
        return session.producer_model
    chat = type(session).objects.filter(pk=session.pk)
    if pinned := chat.values_list("producer_model", flat=True).get():
        session.producer_model = pinned
        return pinned
    first_model = (
        ModelCall.objects.filter(session=session, purpose="produce")
        .values_list("model", flat=True)
        .first()
    )
    if first_model is None:
        model: str = settings.PRODUCER_MODEL
    elif first_model in catalog.PRODUCER_MODELS:
        model = first_model
    else:
        # Older chats have calls from before the global switch to Opus. Keep them on Opus.
        model = catalog.PRODUCER_MODEL
    if pin:
        # Two workers using different box settings must agree if both try to start the chat.
        if not chat.filter(producer_model="").update(producer_model=model):
            model = chat.values_list("producer_model", flat=True).get()
        session.producer_model = model
    return model


def take_turn(
    *,
    session: Session,
    purpose: str,
    instructions: str,
    conversation: Sequence[Happened],
    tools: Sequence[ToolSpec],
    since: datetime | None = None,
    on_reasoning_dropped: Callable[[], None] | None = None,
    on_tool_input: Callable[[ToolInputSoFar], None] | None = None,
    on_compaction_room: Callable[[], Sequence[Happened]] | None = None,
) -> Turn:
    """Give an agent its conversation and the tools it may call, and have it take one turn:
    say something, ask for tools, or both. The pictures its tools handed back are shown
    with their labels. Claude reuses uploads of those pictures. An agent whose conversations
    start afresh passes when this one started (`since`): a turn taken in
    an earlier one, handed the same words, isn't this one's to take again. When the model
    refuses the reasoning given back and the turn is taken without it, the developer notice
    is recorded and `on_reasoning_dropped` is told. A provider that streams a tool call's
    input as it is written tells `on_tool_input` (`ToolSpec.streams_input`)."""
    handoff, shown = _turn_input(conversation, tools)
    # The reasoning given back is sent, but neither recorded nor matched: it is the model's
    # own, encrypted, and the same conversation without it is the same turn.
    record_handoff = _without_reasoning(handoff)
    reasoning_dropped = False

    def drop_reasoning(detail: str) -> None:
        nonlocal reasoning_dropped
        reasoning_dropped = True
        _reasoning_dropped(session, detail)
        if on_reasoning_dropped is not None:
            on_reasoning_dropped()

    model = (
        producer_model(session, pin=True)
        if purpose == "produce"
        else catalog.MODEL_FOR_PURPOSE[purpose]
    )
    provider = _agents(model)
    uses_file_ids = provider.name == "anthropic"
    measure_cache = purpose == "produce" and (uses_file_ids or model.startswith("gpt-"))
    gpt_producer = measure_cache and model.startswith("gpt-")
    if gpt_producer and session.gpt_producer_settings is None:
        session.refresh_from_db(fields=["gpt_producer_settings"])
    request: TurnRequest

    def keep_gpt_settings(reported: GptProducerSettings) -> None:
        nonlocal request
        # The first actual response fixes the settings even when it reported neither.
        saved = (
            type(session)
            .objects.filter(pk=session.pk, gpt_producer_settings__isnull=True)
            .update(gpt_producer_settings=reported)
        )
        if saved:
            session.gpt_producer_settings = reported
        else:
            session.refresh_from_db(fields=["gpt_producer_settings"])
        # A filtered response can cause another provider call within this same turn.
        request = dataclasses.replace(
            request,
            gpt_settings=cast(GptProducerSettings, session.gpt_producer_settings or {}),
            on_gpt_settings=None,
        )

    request = TurnRequest(
        purpose=purpose,
        model=model,
        instructions=instructions,
        handoff=handoff,
        tools=tuple(tools),
        images=tuple(shown) if uses_file_ids else tuple(_load(image) for image in shown),
        on_reasoning_dropped=drop_reasoning,
        on_file_rejected=partial(_file_rejected, session) if uses_file_ids else None,
        load_image=load_for_claude if uses_file_ids else None,
        on_tool_input=on_tool_input,
        gpt_settings=cast(
            GptProducerSettings, (session.gpt_producer_settings or {}) if gpt_producer else {}
        ),
        on_gpt_settings=(
            keep_gpt_settings if gpt_producer and session.gpt_producer_settings is None else None
        ),
        direct=uses_file_ids and _on_direct(session),
        on_bedrock_busy=_may_go_direct(session) if uses_file_ids else None,
        on_bedrock_failed=_may_go_direct(session, failed=True) if uses_file_ids else None,
        on_overload_wait=_waits_out_overload(session) if uses_file_ids else None,
        bedrock_door=_bedrock_door(session) if uses_file_ids else "",
        on_bedrock_door=_may_change_door(session) if uses_file_ids else None,
    )
    images = _shown(shown)
    # A turn paid for before the worker stopped, but not yet kept, is taken again for free.
    answered = _answered_before(
        record_handoff, purpose=purpose, session=session, images=images, since=since
    )
    if answered is not None:
        return _turn_from(answered)
    previous = None
    if measure_cache:
        turns = ModelCall.objects.filter(session=session, purpose=purpose)
        last_attempt = previous = turns.last()
        if last_attempt is not None:
            if not uses_file_ids and last_attempt.outcome != ModelCall.Outcome.SUCCEEDED:
                previous = turns.filter(outcome=ModelCall.Outcome.SUCCEEDED).last()
            # A billed but unusable turn can set a cache boundary too. A request that
            # failed before the provider answered leaves the older boundary in place.
            cache_end = (
                last_attempt.cache_end
                or turns.exclude(cache_end="").values_list("cache_end", flat=True).last()
            )
            if cache_end:
                request = dataclasses.replace(request, previous_cache_end=cache_end)

    def measure(call: ModelCall) -> None:
        _log_producer_cache(session, previous, call)

    def take(on_openai: bool = False) -> _Made[Turn]:
        # Any fallback after the provider discarded encrypted items uses the same input.
        attempt = (
            dataclasses.replace(request, handoff=record_handoff) if reasoning_dropped else request
        )

        def ask(given: TurnRequest) -> TurnReply:
            if on_openai:
                return provider.take_turn(given, on_openai=True)
            return provider.take_turn(given)

        reply = _with_service_compaction(session, attempt, on_openai, ask)
        # Kept with what the turn did, so its record and its trace show why it chose.
        output: dict[str, Any] = {"reasoning": reply.reasoning} if reply.reasoning else {}
        if reply.thinking_mismatches is not None:
            output["thinking_mismatches"] = reply.thinking_mismatches
        turn = (
            _without_unrecordable_step_lines(reply.turn) if purpose == "scene_agent" else reply.turn
        )
        return _Made(
            result=turn,
            output={**_turn_output(turn), **output},
            bill=_Bill(
                cost_usd=catalog.cost_usd(
                    request.model,
                    reply.input_tokens,
                    reply.output_tokens,
                    cached_tokens=reply.cached_tokens,
                    cache_write_tokens=reply.cache_write_tokens,
                ),
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                cached_tokens=reply.cached_tokens,
                cache_write_tokens=reply.cache_write_tokens,
                cache_end=reply.cache_end,
            ),
        )

    told = _Told(instructions, tuple(tools))
    if provider.name == "anthropic":
        try:
            # Anthropic retries transient failures itself, with no route to another provider.
            return _recorded(
                None,
                purpose,
                request.model,
                provider.name,
                record_handoff,
                take,
                images,
                session=session,
                told=told,
                remake=False,
                retry=False,
                save_intent=measure_cache,
                on_recorded=measure if measure_cache else None,
            )
        except (OutsideServiceDown, UnusableReply, ModelRequestFailed) as error:
            _record_claude_failure(session, error)
            raise

    def refit_for_compaction() -> tuple[Handoff, list[dict[str, str]]]:
        nonlocal request, record_handoff
        assert on_compaction_room is not None
        fitted, fitted_pictures = _turn_input(on_compaction_room(), tools)
        request = dataclasses.replace(
            request, handoff=fitted, images=tuple(_load(image) for image in fitted_pictures)
        )
        record_handoff = _without_reasoning(fitted)
        return record_handoff, _shown(fitted_pictures)

    return _text_recorded(
        None,
        purpose,
        request.model,
        provider.name,
        record_handoff,
        take,
        images,
        session=session,
        told=told,
        save_intent=measure_cache,
        on_recorded=measure if measure_cache else None,
        on_compaction_room=refit_for_compaction if on_compaction_room is not None else None,
    )


def _record_claude_failure(
    session: Session, error: OutsideServiceDown | UnusableReply | ModelRequestFailed
) -> None:
    from chat.models import Message
    from jobs import notices

    if isinstance(error, OutsideServiceDown):
        kind = notices.CLAUDE_SERVICE_DOWN
    elif isinstance(error, UnusableReply):
        kind = notices.CLAUDE_REPLY_UNUSABLE
    else:
        kind = notices.CLAUDE_REQUEST_FAILED
    notices.record(session, kind, str(error), Message.Level.PROBLEM)


def _reasoning_dropped(session: Session, detail: str) -> None:
    from chat.models import Message
    from jobs import notices

    notices.record(session, notices.REASONING_DROPPED, detail, Message.Level.PROBLEM)


def _falls_back() -> bool:
    """Whether a Claude call Bedrock is too busy for may go to the direct API."""
    return bool(
        settings.CLAUDE_BEDROCK_API_KEY
        and settings.CLAUDE_API_KEY
        and settings.CLAUDE_FALLBACK_TO_DIRECT
    )


def _on_direct(session: Session) -> bool:
    """Whether the chat's Claude calls go to the direct API (Bedrock was too busy), read
    afresh: another call of the chat may have moved it since `session` was loaded."""
    from chat.models import Session

    if not _falls_back():
        return False
    return (
        Session.objects.filter(pk=session.pk, claude_on_direct=True)
        .filter(owner__is_staff=False)
        .exists()
    )


def _may_go_direct(
    session: Session, *, moves_chat: bool = True, failed: bool = False
) -> Callable[[str], None] | None:
    """What a Claude call of the chat tells once Bedrock was too busy for it, or with `failed`
    failed it in another way, and the direct API answered; None for a staff chat or one made
    before accounts, which keeps to Bedrock (Julian, Dec 16-17: only users' chats fall back).
    A call that doesn't `moves_chat` (a summary, taken while the chat is idle) only records
    it."""

    if not _falls_back() or _staff_chat(session):
        return None
    return partial(_went_direct, session, moves_chat=moves_chat, failed=failed)


def _staff_chat(session: Session) -> bool:
    """Staff accounts, including the machine account, and chats made before accounts."""
    from chat.models import Session

    return not Session.objects.filter(pk=session.pk, owner__is_staff=False).exists()


def _waits_out_overload(session: Session) -> Callable[[float, bool], None] | None:
    """What a Producer turn of the chat tells once it waited out an overloaded Bedrock; None
    for a user's chat, which gives up after the quick tries, then falls back to the direct
    API where it can (Julian, Dec 16: only staff chats wait, users' chats as before). A chat
    made before accounts counts as staff, as in `_may_go_direct`."""
    if not settings.CLAUDE_BEDROCK_API_KEY or not _staff_chat(session):
        return None
    return partial(_overload_waited, session)


def _overload_waited(session: Session, seconds: float, answered: bool) -> None:
    from chat.models import Message
    from jobs import notices

    if answered:
        text = f"Bedrock was overloaded; after waiting {seconds:.0f} s, it answered."
    else:
        text = f"Bedrock was overloaded; after waiting {seconds:.0f} s, it was still overloaded."
    logger.warning("Chat %s: %s", session.pk, text)
    notices.record(
        session,
        notices.CLAUDE_BEDROCK_WAITED,
        text,
        Message.Level.INFO if answered else Message.Level.PROBLEM,
    )


def _went_direct(session: Session, detail: str, *, moves_chat: bool, failed: bool) -> None:
    """Bedrock was too busy for one of the chat's Claude calls, or with `failed` failed it in
    another way, and the direct API answered: with `moves_chat`, the chat's calls stay direct
    until its work is done (agents.loop moves it back)."""
    from chat.models import Message, Session
    from jobs import notices

    why = "failed" if failed else "busy"
    if moves_chat:
        Session.objects.filter(pk=session.pk).update(claude_on_direct=True)
        logger.warning(
            "Claude route for chat %s: Bedrock -> direct (Bedrock %s: %s)", session.pk, why, detail
        )
    notices.record(
        session,
        notices.CLAUDE_BEDROCK_FAILED if failed else notices.CLAUDE_BEDROCK_BUSY,
        f"Bedrock {'failed' if failed else 'was too busy'}, so Claude was asked on the direct "
        f"API: {detail}",
        Message.Level.PROBLEM,
    )


def _bedrock_door(session: Session) -> str:
    """The Bedrock door the chat's Claude calls start at, read afresh: another call of the
    chat may have moved it since `session` was loaded."""
    from chat.models import Session

    door = Session.objects.filter(pk=session.pk).values_list("claude_bedrock_door", flat=True)
    return door.first() or ""


def _may_change_door(session: Session, *, moves_chat: bool = True) -> Callable[[str, str], None]:
    """What a Claude call of the chat tells once a later Bedrock door answered it, the first
    being too busy. Every chat, staff too: it is still Bedrock (Julian, Dec 16). A call that
    doesn't `moves_chat` (a summary, taken while the chat is idle) only records it."""
    return partial(_bedrock_door_changed, session, moves_chat=moves_chat)


def _bedrock_door_changed(session: Session, door: str, detail: str, *, moves_chat: bool) -> None:
    """With `moves_chat`, the chat's calls start at `door` until its work is done (agents.loop
    moves it back): the doors don't share the prompt cache, so hopping costs a full read."""
    from chat.models import Message, Session
    from jobs import notices

    if moves_chat:
        Session.objects.filter(pk=session.pk).update(claude_bedrock_door=door)
        logger.warning(
            "Claude route for chat %s: Bedrock -> Bedrock %s door (busy: %s)",
            session.pk,
            door,
            detail,
        )
    notices.record(
        session,
        notices.CLAUDE_BEDROCK_OTHER_DOOR,
        f"Bedrock's first door was too busy, so Claude was asked on its {door} door: {detail}",
        Message.Level.PROBLEM,
    )


def _file_rejected(session: Session) -> None:
    from chat.models import Message
    from jobs import notices

    notices.record(
        session,
        notices.CLAUDE_FILE_REJECTED,
        "Claude no longer had an uploaded picture. Uploading every picture again before retrying.",
        Message.Level.PROBLEM,
    )


def summarize_producer(
    session: Session,
    *,
    instructions: str,
    tools: Sequence[ToolSpec],
    conversation: Sequence[Happened],
    summary_instructions: str,
    on_recorded: Callable[[ModelCall], None],
) -> dict[str, Any]:
    """Ask the chat's model to summarize the old part of a conversation and record the bill."""
    purpose = "summarize_producer"
    model = producer_model(session)
    if not model.startswith("claude-"):
        return compact_producer(
            session,
            instructions=instructions,
            tools=tools,
            conversation=conversation,
            on_recorded=on_recorded,
        )

    handoff, shown = _turn_input(conversation, tools)
    request = TurnRequest(
        purpose,
        model,
        instructions,
        handoff,
        tuple(tools),
        tuple(shown),
        on_reasoning_dropped=partial(_reasoning_dropped, session),
        on_file_rejected=partial(_file_rejected, session),
        load_image=load_for_claude,
        direct=_on_direct(session),
        on_bedrock_busy=_may_go_direct(session, moves_chat=False),
        on_bedrock_failed=_may_go_direct(session, moves_chat=False, failed=True),
        bedrock_door=_bedrock_door(session),
        on_bedrock_door=_may_change_door(session, moves_chat=False),
    )
    provider = _anthropic()

    def make() -> _Made[dict[str, Any]]:
        reply = provider.summarize(request, summary_instructions)
        total_input = reply.fresh + reply.read + reply.written
        return _Made(
            result=reply.block,
            output={"returned_summary": True},
            bill=_Bill(
                cost_usd=catalog.cost_usd(
                    model,
                    total_input,
                    reply.output_tokens,
                    cached_tokens=reply.read,
                    cache_write_tokens=reply.written,
                ),
                input_tokens=total_input,
                output_tokens=reply.output_tokens,
                cached_tokens=reply.read,
                cache_write_tokens=reply.written,
            ),
        )

    return _recorded(
        None,
        purpose,
        model,
        provider.name,
        _without_reasoning(handoff),
        make,
        _shown(shown),
        session=session,
        told=_Told(instructions, tuple(tools)),
        remake=False,
        retry=False,
        save_intent=True,
        on_recorded=on_recorded,
    )


def compact_producer(
    session: Session,
    *,
    instructions: str,
    conversation: Sequence[Happened],
    on_recorded: Callable[[ModelCall], None],
    tools: Sequence[ToolSpec] = (),
    on_openai: bool | None = None,
) -> dict[str, Any]:
    """Compact on the Producer's route, or explicitly on one service after a refusal."""
    purpose = "summarize_producer"
    model = producer_model(session)
    handoff, shown = _turn_input(conversation, tools)
    request = TurnRequest(
        purpose,
        model,
        instructions,
        handoff,
        tuple(tools),
        tuple(_load(image) for image in shown),
        on_reasoning_dropped=partial(_reasoning_dropped, session),
        gpt_settings=cast(GptProducerSettings, session.gpt_producer_settings or {}),
    )
    provider = cast(CompactingProvider, _override) if _override is not None else _openai()
    told = _Told(instructions, tuple(tools))
    record_handoff = _without_reasoning(handoff)
    images = _shown(shown)

    def make(direct: bool) -> _Made[dict[str, Any]]:
        reply = _with_service_compaction(
            session, request, direct, lambda given: provider.compact(given, on_openai=direct)
        )
        return _Made(
            result={
                "type": OPENAI_COMPACTION,
                "service": _compaction_service(direct),
                "items": reply.items,
            },
            output={"returned_summary": True},
            bill=_Bill(
                cost_usd=catalog.cost_usd(
                    model,
                    reply.input_tokens,
                    reply.output_tokens,
                    cached_tokens=reply.cached_tokens,
                    cache_write_tokens=reply.cache_write_tokens,
                ),
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                cached_tokens=reply.cached_tokens,
                cache_write_tokens=reply.cache_write_tokens,
            ),
        )

    if on_openai is None:
        return _text_recorded(
            None,
            purpose,
            model,
            "openai",
            record_handoff,
            make,
            images,
            session=session,
            told=told,
            save_intent=True,
            on_recorded=on_recorded,
        )
    return _recorded(
        None,
        purpose,
        model,
        _compaction_service(on_openai),
        record_handoff,
        lambda: make(on_openai),
        images,
        session=session,
        told=told,
        remake=False,
        retry=False,
        save_intent=True,
        on_recorded=on_recorded,
    )


def _compaction_service(on_openai: bool) -> str:
    return AZURE_TEXT if settings.OPENAI_TEXT_ON_AZURE and not on_openai else "openai"


def _with_service_compaction[Answer](
    session: Session,
    request: TurnRequest,
    on_openai: bool,
    ask: Callable[[TurnRequest], Answer],
) -> Answer:
    conversation = request.handoff.conversation
    if request.model.startswith("claude-") or not conversation:
        return ask(request)
    summary = conversation[0]
    if not isinstance(summary, Summary) or summary.block.get("type") != OPENAI_COMPACTION:
        return ask(request)

    from agents.producer_summary import compaction_for_service

    service = _compaction_service(on_openai)

    def with_block(block: dict[str, Any]) -> TurnRequest:
        count = len(request.images) + compaction_picture_count(block["items"])
        if request.purpose == "produce" and count > settings.PRODUCER_PICTURES_MOST_COUNT:
            raise CompactionNeedsPictureRoom(
                f"The saved GPT summary leaves room for fewer pictures on {service}."
            )
        materialized = summary.model_copy(update={"block": block})
        handoff = request.handoff.model_copy(
            update={"conversation": [materialized, *conversation[1:]]}
        )
        return dataclasses.replace(request, handoff=handoff)

    if "items" in summary.block:  # An already materialized summary from a direct caller.
        block = summary.block
    else:
        block = compaction_for_service(session, summary.summary_id, service)
    try:
        return ask(with_block(block))
    except CompactionRefused as error:
        native = compaction_for_service(session, summary.summary_id, service, rebuild=True)
        retry = with_block(native)
        if error.reasoning_dropped:
            retry = dataclasses.replace(retry, handoff=_without_reasoning(retry.handoff))
        return ask(retry)


def _log_producer_cache(session: Session, previous: ModelCall | None, call: ModelCall) -> None:
    from agents.models import PictureLeft, ProducerSummary
    from chat.models import Message
    from jobs import notices

    read = call.cache_read_input_tokens
    elapsed = (call.created_at - previous.created_at).total_seconds() if previous else None
    claude = call.model.startswith("claude-")
    warm_seconds = _CLAUDE_CACHE_WARM_SECONDS if claude else _GPT_CACHE_WARM_SECONDS
    logger.info(
        "Producer call %s cache: fresh=%s read=%s written=%s share_read=%s "
        "seconds_since_previous=%s",
        call.pk,
        call.fresh_input_tokens,
        read,
        call.cache_write_input_tokens,
        round(read / call.input_tokens, 3) if read is not None and call.input_tokens else None,
        elapsed,
    )
    if (
        previous is None
        or elapsed is None
        or not 0 <= elapsed < warm_seconds
        or read is None
        or previous.provider != call.provider
        # A GPT attempt can be billed and refused before the other service answers the turn.
        or (not claude and call.outcome != ModelCall.Outcome.SUCCEEDED)
        or ProducerSummary.objects.filter(
            session=session,
            saved_at__gt=previous.created_at,
            saved_at__lte=call.created_at,
        ).exists()
        # Pictures that left for room change the conversation's start, as a summary does.
        or PictureLeft.objects.filter(
            session=session,
            created_at__gt=previous.created_at,
            created_at__lte=call.created_at,
        ).exists()
    ):
        return
    previous_read = previous.cache_read_input_tokens
    previous_written = previous.cache_write_input_tokens
    if previous_read is None or previous_written is None:
        return
    previous_cached = previous_read + previous_written
    if read < _CACHE_MIN_READ_SHARE * previous_cached:
        notices.record(
            session,
            notices.CLAUDE_CACHE_MISS if claude else notices.GPT_CACHE_MISS,
            f"{'Claude' if claude else 'GPT'} read {read} cached input tokens on call {call.pk}; "
            f"the previous call {previous.pk} read or wrote {previous_cached}.",
            Message.Level.PROBLEM,
        )


def replay_turn(
    record: ModelCall, conversation: Sequence[Happened], tools: Sequence[ToolSpec]
) -> Turn | None:
    """Read this paid turn only if its conversation, tools and pictures still match."""
    handoff, shown = _turn_input(conversation, tools)
    answered = _answered_before(
        _without_reasoning(handoff), purpose=record.purpose, images=_shown(shown), pk=record.pk
    )
    return _turn_from(answered) if answered is not None else None


def _without_reasoning(handoff: TurnHandoff) -> TurnHandoff:
    """`handoff` without the reasoning items given back with its tool uses."""
    return handoff.model_copy(
        update={
            "conversation": [
                each.model_copy(update={"reasoning": []})
                if isinstance(each, ToolUse) and each.reasoning
                else each
                for each in handoff.conversation
            ]
        }
    )


def _turn_input(
    conversation: Sequence[Happened], tools: Sequence[ToolSpec]
) -> tuple[TurnHandoff, list[Image]]:
    handoff = TurnHandoff(conversation=list(conversation), tools=[tool.name for tool in tools])
    # Validate again here rather than trusting the caller built the handoff properly.
    data = handoff.model_dump()
    for item, each in zip(data["conversation"], handoff.conversation, strict=True):
        item["source_id"] = each.source_id
    handoff = TurnHandoff.model_validate(data)
    return handoff, [
        Image(label=picture.label, key=picture.key)
        for each in handoff.conversation
        for picture in each.pictures
    ]


def last_turn_given(session: Session, purpose: str) -> list[Happened] | None:
    """The conversation an agent was given for its last turn paid for in the session, or
    None if it hasn't taken one."""
    last = ModelCall.objects.filter(
        session=session, purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED
    ).last()
    return TurnHandoff.model_validate(last.handoff).conversation if last else None


def _turn_output(turn: Turn) -> dict[str, Any]:
    """A turn as its model call records it."""
    output: dict[str, Any] = {
        "says": turn.says,
        "calls": [
            {"call_id": call.call_id, "tool": call.tool, "arguments": call.arguments}
            for call in turn.calls
        ],
    }
    if turn.reasoning_items:
        output["reasoning_items"] = list(turn.reasoning_items)
    return output


def _without_unrecordable_step_lines(turn: Turn) -> Turn:
    """A broken optional explanation must not lose the turn or its paid work."""
    calls = []
    for call in turn.calls:
        line = call.arguments.get("step_line")
        if line is not None and step_line_text(line) is None:
            arguments = call.arguments.copy()
            del arguments["step_line"]
            call = dataclasses.replace(call, arguments=arguments)
        calls.append(call)
    return dataclasses.replace(turn, calls=tuple(calls))


def _turn_from(output: dict[str, Any]) -> Turn:
    """The turn a model call recorded."""
    return Turn(
        says=output["says"],
        calls=tuple(ToolRequest(**call) for call in output["calls"]),
        reasoning_items=tuple(output.get("reasoning_items") or ()),
    )


@text_step(if_unset=True)
def call_model[Out: BaseModel](
    *,
    job: Job | None,
    purpose: str,
    instructions: str,
    handoff: Handoff,
    output: type[Out],
    images: Sequence[Image] = (),
    full_size_images: bool = False,
    pay_once: bool | Literal["tool"] = False,
    images_may_move: bool = False,
    single_attempt: bool = False,
    retry_on_safety_filter: bool = True,
    save_intent: bool = False,
) -> Out:
    """Ask a model for `output`. `images` are pictures shown alongside the handoff, read
    here from the file store so the record of which were shown can't disagree with what
    was sent. Set `full_size_images` for pictures whose fine print needs their stored
    resolution. With `pay_once`, what the job's model already answered for this same handoff
    and images is handed back, and nothing is paid. With `images_may_move` too, the same
    handoff is enough: for pictures stored again under new keys, as a page's photos are when
    it is read again, and named in the handoff by where they came from. Use `"tool"` to
    reuse only within the current tool call. A `single_attempt` skips provider fallback
    and retries for an optional call whose absence the caller handles. Set
    `retry_on_safety_filter=False` to keep a first safety refusal even when other retries
    and corrections to the answer's shape remain available. With `save_intent`, the call's
    start is saved before asking the provider, so a caller can observe uncertain work."""
    # Validate again here rather than trusting the caller built the handoff properly.
    handoff = type(handoff).model_validate(handoff.model_dump())
    request = ModelRequest(
        purpose=purpose,
        model=catalog.MODEL_FOR_PURPOSE[purpose],
        instructions=instructions,
        handoff=handoff,
        output=output,
        images=tuple(_load(image, full_size=full_size_images) for image in images),
    )
    tool = _running_tool.get() if pay_once == "tool" else None
    if tool is not None or (pay_once is True and job is not None):
        answered = _answered_before(
            handoff,
            purpose=purpose,
            job=job,
            tool=tool,
            images=_shown(request.images),
            images_may_move=images_may_move,
        )
        if answered is not None:
            return output.model_validate(answered)
    provider = _provider()

    def ask(request: ModelRequest[Out]) -> Out:
        def complete(on_openai: bool) -> _Made[Out]:
            admission = (
                service_limits.slot("video_watcher", job=job)
                if purpose in {"watch_video", "probe_video", "label_reference_ad"}
                else nullcontext()
            )
            with admission:
                reply = (
                    provider.complete(request, on_openai=True)
                    if on_openai
                    else provider.complete(request)
                )
            judgement = reply.output if isinstance(reply.output, Judgement) else None
            return _Made(
                result=reply.output,
                output=reply.output.model_dump(mode="json"),
                bill=_Bill(
                    cost_usd=catalog.cost_usd(
                        request.model, reply.input_tokens, reply.output_tokens
                    )
                    + catalog.web_search_cost_usd(reply.web_searches),
                    input_tokens=reply.input_tokens,
                    output_tokens=reply.output_tokens,
                ),
                decision=judgement.decision if judgement else "",
                reason=judgement.reason if judgement else "",
            )

        return _text_recorded(
            job,
            purpose,
            request.model,
            provider.name,
            handoff,
            complete,
            _shown(request.images),
            told=_Told(request.instructions),
            single_attempt=single_attempt,
            retry_on_safety_filter=retry_on_safety_filter,
            save_intent=save_intent,
        )

    try:
        return ask(request)
    except AnswerBrokeItsRules as first:
        if single_attempt or not _asks_again.get():
            raise
        broke = first
    asks_left = ASKS_AGAIN
    while True:
        asks_left -= 1
        # Each ask again is told only the rule the last answer broke.
        try:
            return ask(_told_why(request, instructions, broke))
        except AnswerBrokeItsRules as again:
            if asks_left <= 0:
                raise
            broke = again


def ask_measured[Out: BaseModel](
    request: ModelRequest[Out], *, azure_only: bool = False
) -> ModelReply[Out]:
    """One eval ask with its usage, for the caller's durable cost record.

    Busy services keep the usual retries. Refusals and malformed answers propagate;
    no answer-shape rewrite or provider fallback can change an eval's question.
    """
    if azure_only and _override is None and not settings.OPENAI_TEXT_ON_AZURE:
        from .types import NotSetUp

        raise NotSetUp("The eval judge needs the configured Azure text and vision account")
    provider = _provider()
    return with_retries(lambda: provider.complete(request))


def ask_unrecorded[Out: BaseModel](request: ModelRequest[Out]) -> Out:
    """Ask a model with no job and no record kept: for an eval re-asking a check on saved
    inputs, outside any ad. A busy service is tried again, and a broken answer asked again,
    told why, as an ad's call is."""
    provider = _provider()
    asks_left = ASKS_AGAIN

    def answer(asking: ModelRequest[Out]) -> Out:
        return with_retries(lambda: provider.complete(asking).output)

    try:
        return answer(request)
    except AnswerBrokeItsRules as first:
        broke = first
    while True:
        try:
            return answer(_told_why(request, request.instructions, broke))
        except AnswerBrokeItsRules as again:
            if asks_left <= 1:
                raise
            asks_left -= 1
            broke = again


def _told_why[Out: BaseModel](
    request: ModelRequest[Out], instructions: str, broke: AnswerBrokeItsRules
) -> ModelRequest[Out]:
    """`request` asked again: its `instructions` followed by the rule its last answer broke."""
    return dataclasses.replace(
        request,
        instructions=f"{instructions}\n\n{ANSWER_AGAIN.format(error=rules_broken(broke))}",
    )


@text_step(if_unset=True)
def past_the_safety_filter[Answer](
    ask: Callable[[list[Image]], Answer],
    images: Sequence[Image],
    *,
    may_leave_out: Callable[[Image], bool] = lambda _: True,
    fewest_kept: int = 0,
) -> tuple[Answer, list[Image]]:
    """`ask`'s answer shown `images`, and the pictures left out to get it (requirement 22). A
    model's safety filter refuses a whole call over one picture it objects to, often wrongly,
    so when it refuses, the pictures `may_leave_out` allows are left out one at a time, last
    first, then all together, and the first answer had is given back. A try that would keep
    fewer than `fewest_kept` of those pictures isn't made. `ask` is handed the pictures to
    show, in their order, and builds the rest of the call from them. Raises the filter's
    BlockedBySafetyFilter when every try is refused."""
    images = list(images)
    try:
        return ask(images), []
    except BlockedBySafetyFilter as error:
        # What the model made was refused, not a picture it was shown: leaving one out is
        # no cure.
        if error.of_what_was_made:
            raise
        refused = error
    # A picture shown twice is one picture: left out, every copy of it goes.
    droppable = list(dict.fromkeys(image for image in images if may_leave_out(image)))
    tries = [[image] for image in reversed(droppable)]
    if len(droppable) > 1:
        tries.append(droppable)
    for left in tries:
        if len(droppable) - len(left) < fewest_kept:
            continue
        try:
            return ask([image for image in images if image not in left]), left
        except BlockedBySafetyFilter as error:
            refused = error
    raise refused


# The most probes made to find which of a call's pictures the safety filter refuses, besides
# the one call on what is left (#228 review S2): halving finds one refused picture of 25-50 in
# about 5, two in about 14; the watcher's search of a refused video has the same cap (#210
# point 3). Pictures still unsorted when it is reached count as refused.
MOST_REFUSED_PROBES = 16


def refused_by_halving[Picture](
    refuses: Callable[[list[Picture]], bool],
    pictures: list[Picture],
    *,
    most_probes: int = MOST_REFUSED_PROBES,
) -> list[Picture]:
    """The `pictures`, all of them together refused by the safety filter, that it refuses,
    found by halving (requirement 22): the first half of a group holding one is probed alone,
    a refused half halved again, down to single pictures, the other half probed when the
    first held one, at most `most_probes` probes. `refuses` probes a group: whether
    the filter refuses it. A picture left alone in a group known to hold one is refused
    without a probe, so pictures refused only together are named wrongly: the last one."""
    refused: list[Picture] = []
    # Groups known to hold a refused picture (all of them, to start: they were refused), and
    # groups not known either way.
    holding: list[list[Picture]] = [pictures]
    unknown: list[list[Picture]] = []
    probes = 0
    while holding or unknown:
        if holding:
            group = holding.pop(0)
            if len(group) == 1:
                refused += group
                continue
            first, second = _halves(group)
            if probes == most_probes:
                refused += group
                continue
            probes += 1
            if refuses(first):
                # The second half is not known either way once the first holds one.
                holding.append(first)
                unknown.append(second)
            else:
                holding.append(second)
            continue
        group = unknown.pop(0)
        if probes == most_probes:
            refused += group
            continue
        probes += 1
        if refuses(group):
            holding.append(group)
    return [picture for picture in pictures if picture in refused]


def refused_by_filter[Picture](
    ask: Callable[[list[Picture]], object], shown: list[Picture]
) -> bool:
    """Whether the safety filter refuses `ask` showing `shown`."""
    try:
        ask(shown)
    except BlockedBySafetyFilter:
        return True
    return False


def _halves[Picture](pictures: list[Picture]) -> tuple[list[Picture], list[Picture]]:
    middle = (len(pictures) + 1) // 2
    return pictures[:middle], pictures[middle:]


def draw_picture(
    *, job: Job | None, purpose: str, prompt: str, quality: PictureQuality | None = None
) -> str:
    """Have a model draw a picture. Returns its key in the file store."""
    before_paying(purpose)
    handoff = PortraitHandoff(prompt=prompt, quality=quality)
    model = catalog.MODEL_FOR_PURPOSE[purpose]

    def draw(provider: PictureProvider, on: str, on_azure: bool) -> Picture:
        return provider.draw(
            model=on, prompt=handoff.prompt, quality=quality or "high", on_azure=on_azure
        )

    key = _picture_made(job, purpose, model, handoff, draw)
    _sent_copy_ahead(job, key)
    return key


class _PictureEditOptions(TypedDict, total=False):
    moderation: PictureModeration


def edit_picture(
    *,
    job: Job | None,
    purpose: str,
    prompt: str,
    pictures: Sequence[str],
    keep_shape: bool = False,
    details: dict[str, Any] | None = None,
    quality: PictureQuality | None = None,
    size: str | None = None,
    moderation: PictureModeration | None = None,
    retry_on_safety_filter: bool = True,
    single_attempt: bool = False,
    only_openai: bool = False,
) -> str:
    """Have a model make a picture from `pictures`, given by their keys in the file store,
    as `prompt` says. Each is sent whole, not shrunk: they are what the new picture is made
    of. It is drawn at `size` ("<width>x<height>") when given, else at EDIT_SIZE, or, to
    `keep_shape`, at the size closest to the first picture's shape (catalog.edit_size): a
    cut-out or a paint of a photo (#273 point 1).
    Returns the new picture's key in the file store. `details` are kept on its model call
    record for the caller. `moderation="low"` selects OpenAI's low setting on edits.
    Azure uses its deployment setting. An edit always moves down the picture models' order
    (`_picture_made`): `retry_on_safety_filter=False` keeps OpenAI's first refusal, and
    `single_attempt=True` asks no model twice. `only_openai` skips Azure, for an edit Azure's
    safety filter already refused."""
    before_paying(purpose)
    handoff = PictureEditHandoff(
        prompt=prompt,
        pictures=list(pictures),
        details=details or {},
        quality=quality,
        size=size,
        moderation=moderation,
    )
    model = catalog.MODEL_FOR_PURPOSE[purpose]

    def edit(provider: PictureProvider, on: str, on_azure: bool) -> Picture:
        given = [_upright(file_store.read(key)) for key in handoff.pictures]
        size = handoff.size or EDIT_SIZE
        if keep_shape:
            with PIL.Image.open(io.BytesIO(given[0])) as first:
                size = catalog.edit_size(*first.size)
        options: _PictureEditOptions = {}
        if not on_azure and handoff.moderation is not None:
            options["moderation"] = handoff.moderation
        editing = EDITING_FOR.set(purpose)
        try:
            return provider.edit(
                model=on,
                prompt=handoff.prompt,
                pictures=given,
                size=size,
                quality=quality or "high",
                on_azure=on_azure,
                **options,
            )
        finally:
            EDITING_FOR.reset(editing)

    key = _picture_made(
        job,
        purpose,
        model,
        handoff,
        edit,
        remake=retry_on_safety_filter,
        single_attempt=single_attempt,
        only_openai=only_openai,
    )
    _sent_copy_ahead(job, key)
    return key


def _upright(content: bytes) -> bytes:
    """`content` turned the way up a phone's note in it says, without the note, so the
    picture model sees what the checks see and its shape is the one asked for; `content`
    itself when it has no such note or can't be opened (the model says so)."""
    try:
        with PIL.Image.open(io.BytesIO(content)) as picture:
            if picture.getexif().get(PIL.ExifTags.Base.Orientation, 1) == 1:
                return content
            file_format = picture.format or "PNG"
            upright = PIL.ImageOps.exif_transpose(picture)
            turned = io.BytesIO()
            upright.save(turned, format=file_format)
            return turned.getvalue()
    except OSError, PIL.Image.DecompressionBombError:
        return content


# The size a picture made from other pictures is drawn at, upright: the starting picture is
# what the clip is made from, and small label print on the product only stays readable at
# this size.
EDIT_SIZE = "1152x2048"


# The provider recorded for a picture drawn on our Azure copies of the picture models.
AZURE_PICTURES = "azure"


def refused_everywhere(calls: QuerySet[ModelCall]) -> QuerySet[ModelCall]:
    """The picture `calls` whose safety-filter refusal was the picture's last word. Azure's
    never is: it passes the picture to the next model, which may have drawn it."""
    return calls.filter(error__startswith=f"{BlockedBySafetyFilter.__name__}:").exclude(
        provider=AZURE_PICTURES
    )


def unfinished_on_azure(call: ModelCall) -> bool:
    """Whether `call`, a picture's latest, left the picture unfinished: Azure failed or refused
    it, and the worker stopped before the next model was asked."""
    return call.provider == AZURE_PICTURES and call.outcome == ModelCall.Outcome.FAILED


# Makes the picture on a provider with a model, on Azure when the last is True.
type _MakePicture = Callable[[PictureProvider, str, bool], Picture]


def _picture_session(job: Job | None) -> Session | None:
    tool_call = _running_tool.get()
    return tool_call.session if tool_call is not None else job.session if job else None


def _picture_made(
    job: Job | None,
    purpose: str,
    model: str,
    handoff: Handoff,
    make: _MakePicture,
    *,
    remake: bool = True,
    single_attempt: bool = False,
    only_openai: bool = False,
) -> str:
    """A picture `make` made, kept in the file store, its key handed back. Each is tried on
    our Azure models in order (catalog.AZURE_PICTURE_MODELS), then on OpenAI's own API (ADR
    0071, Julian 2026-12-30): one that is full, down or out of money, or whose safety filter
    refuses the picture, passes it to the next.

    A user's picture never waits for Azure. Anyone else's does, and goes to OpenAI only once
    Azure's filter refused it on every model. So does a user's in a session OpenAI refused
    for money, as nothing else is left to draw it."""
    session = _picture_session(job)

    def drawn(
        on: str, provider: str, call: Callable[[], _Made[str]], *, remake: bool, retry: bool
    ) -> str:
        return _recorded(
            job,
            purpose,
            on,
            provider,
            handoff if provider != AZURE_PICTURES else _for_azure(handoff),
            call,
            session=session,
            save_intent=_save_picture_intent.get(),
            paid_work=True,
            remake=remake,
            retry=retry,
        )

    def on_openai() -> str:
        provider = _pictures()
        return drawn(
            model,
            provider.name,
            lambda: _limited_picture(job, purpose, model, provider, make),
            remake=remake and not single_attempt,
            retry=not single_attempt,
        )

    def on_azure(on: str) -> str:
        return drawn(
            on,
            AZURE_PICTURES,
            lambda: _kept(purpose, on, make(_pictures(), on, True)),
            remake=False,
            retry=False,
        )

    if only_openai or not settings.AZURE_PICTURES_KEY:
        return on_openai()
    waits = session is None or _staff_chat(session) or _refused_for_money_before(session)
    rounds = 1 if single_attempt else 1 + len(settings.RETRY_DELAYS_SECONDS)
    tries = _AzureTries()
    on_azure_now = partial(_drawn_on_azure, job, session, purpose, on_azure, tries)
    key = on_azure_now(rounds=rounds if waits else None)
    if key is not None:
        return key
    before_paying(purpose)
    try:
        return on_openai()
    except RefusedForMoney as refused:
        if waits:
            raise
        _say_pictures_wait_for_azure(job, session, refused)
        if single_attempt:
            tries.out |= tries.asked
        key = on_azure_now(rounds=rounds)
        if key is None:
            raise
        return key


@dataclass
class _AzureTries:
    """How one picture has gone on our Azure models: those `asked`, those whose safety filter
    `refused` it, and all those `out` of its order, for that or another reason of their own."""

    asked: set[str] = dataclasses.field(default_factory=set)
    refused: set[str] = dataclasses.field(default_factory=set)
    out: set[str] = dataclasses.field(default_factory=set)


def _drawn_on_azure(
    job: Job | None,
    session: Session | None,
    purpose: str,
    draw: Callable[[str], str],
    tries: _AzureTries,
    *,
    rounds: int | None,
) -> str | None:
    """A picture `draw` drew on one of our Azure models, or None when it goes on to OpenAI:
    the safety filter refused it on every model or, with no `rounds`, no model could draw it
    right now. With `rounds`, it waits for a place, and asks the models that were down or out
    of money that many times over, with the usual waits between, before it stops."""
    failed: Exception | None = None
    for turn in range(rounds or 1):
        untried = [model for model in catalog.AZURE_PICTURE_MODELS if model not in tries.out]
        if not untried:
            break
        if turn:
            _wait(settings.RETRY_DELAYS_SECONDS[turn - 1])
        while untried:
            model = service_limits.azure_picture_model(untried, wait=rounds is not None, job=job)
            if model is None:
                return None
            untried.remove(model)
            # The wait for a place can be long, and the ad paused or dropped meanwhile.
            before_paying(purpose)
            tries.asked.add(model)
            try:
                return draw(model)
            except BlockedBySafetyFilter:
                tries.refused.add(model)
                tries.out.add(model)
            except PictureModelFailed as error:
                failed = error
                tries.out.add(model)
            except (OutsideServiceDown, RefusedForMoney) as error:
                failed = error
                if isinstance(error, RefusedForMoney):
                    _say_out_of_money(job, session, "Azure OpenAI", error)
                service_limits.rest_azure_pictures(model, _rest_seconds(error))
    if rounds is None or failed is None or len(tries.refused) == len(catalog.AZURE_PICTURE_MODELS):
        return None
    if not isinstance(failed, PictureModelFailed):
        _say_azure_pictures_stopped(job, session, purpose, rounds, failed)
    raise failed


def _rest_seconds(error: Exception) -> float:
    """How long an Azure model that failed with `error` is sent nothing. One that never
    answered costs each picture two minutes to find out, so it rests longer."""
    if isinstance(error, PictureTimedOut):
        return settings.AZURE_PICTURES_REST_AFTER_TIMEOUT_SECONDS
    said = error.retry_after if isinstance(error, OutsideServiceDown) else None
    return max(
        settings.AZURE_PICTURES_REST_SECONDS, min(said or 0, settings.LONGEST_RETRY_WAIT_SECONDS)
    )


def _for_azure(handoff: Handoff) -> Handoff:
    """`handoff` as Azure gets it: an edit's moderation is its deployment's own setting."""
    if isinstance(handoff, PictureEditHandoff) and handoff.moderation is not None:
        return handoff.model_copy(update={"moderation": None})
    return handoff


def _limited_picture(
    job: Job | None, purpose: str, model: str, provider: PictureProvider, make: _MakePicture
) -> _Made[str]:
    with service_limits.slot("openai_pictures", job=job):
        return _kept(purpose, model, make(provider, model, False))


def _refused_for_money_before(session: Session) -> bool:
    """Whether OpenAI has refused one of `session`'s pictures for money. Read from the calls'
    records, so every worker sees it. Another service out of money, Azure included, says
    nothing of OpenAI's."""
    return (
        ModelCall.objects.filter(
            session=session,
            error__startswith=f"{RefusedForMoney.__name__}:",
            model__in=list(catalog.PRICE_PER_MILLION_PICTURE_TOKENS),
        )
        .exclude(provider=AZURE_PICTURES)
        .exists()
    )


def _say_azure_pictures_stopped(
    job: Job | None,
    session: Session | None,
    purpose: str,
    rounds: int,
    failed: Exception,
) -> None:
    from jobs import notices

    why = "out of credits" if isinstance(failed, RefusedForMoney) else "down"
    instead = (
        "A staff picture is never drawn on OpenAI instead, unless Azure's safety filter refused it."
        if session is None or _staff_chat(session)
        else "OpenAI is out of money, so it could not draw it instead."
    )
    text = (
        f"A picture ({purpose}) stopped: our picture models on Azure were still {why} after "
        f"{rounds} rounds of tries. {instead} Azure's last answer: {failed}"
    )
    logger.warning("%s", text)
    source = job if job is not None else notices.product_for(session) if session else None
    if source is not None:
        notices.post_once(source, notices.AZURE_PICTURES_STOPPED, text)


def _say_pictures_wait_for_azure(
    job: Job | None, session: Session | None, refused: RefusedForMoney
) -> None:
    """Record for the developer, with the ad's warning line, that the session's pictures wait
    for Azure from now on, and say it in the server log."""
    from jobs.notices import post_pictures_wait_for_azure, product_for

    logger.warning(
        "OpenAI refused a picture for money (%s); session %s's pictures wait for Azure from now on",
        refused,
        session.pk if session else None,
    )
    told = job if job is not None else product_for(session) if session else None
    if told is not None:
        post_pictures_wait_for_azure(told)


def _say_out_of_money(
    job: Job | None,
    session: Session | None,
    service: str,
    refused: RefusedForMoney,
    provider: str = "",
) -> None:
    """Record for the developer, once per ad and service, that `service` refused a call
    because our account there is out of money, say it in the server log, and email staff
    (activity/stuck_alerts.py, at most once a Pacific day per account). OpenAI's refusal on
    our Azure copy (`provider` AZURE_TEXT) is named Azure OpenAI."""
    from activity import stuck_alerts
    from jobs.notices import post_out_of_money, product_for

    if service == "OpenAI" and provider == AZURE_TEXT:
        service = "Azure OpenAI"
    logger.warning("%s refused a call for money: %s", service, refused)
    if session is None and job is not None:
        session = job.session
    stuck_alerts.out_of_money(service, str(refused), session)
    told = job if job is not None else product_for(session) if session else None
    if told is not None:
        post_out_of_money(told, service)


def _kept(purpose: str, model: str, picture: Picture) -> _Made[str]:
    """A picture a model made, kept in the file store, with what it was billed for."""
    key = file_store.save(f"{purpose}.{_picture_extension(picture.data)}", picture.data)
    return _Made(
        result=key,
        output={"file": key},
        bill=_Bill(
            cost_usd=catalog.picture_cost_usd(
                model, picture.input_tokens, picture.output_tokens, picture.picture_input_tokens
            ),
            input_tokens=picture.input_tokens,
            output_tokens=picture.output_tokens,
        ),
    )


def transcribe(
    *,
    job: Job | None,
    purpose: str,
    audio_key: str,
    allow_empty: bool = False,
    source_video: str | None = None,
) -> Transcription:
    """Have the audio, given by its key in the file store, written down word by word,
    exactly as it was said."""
    handoff = TranscriptionHandoff(audio=audio_key, source_video=source_video)
    model = catalog.MODEL_FOR_PURPOSE[purpose]
    provider = _transcribers()

    def hear() -> _Made[Transcription]:
        with service_limits.slot("elevenlabs", job=job):
            transcription = TRANSCRIBING_FOR.set(purpose)
            try:
                heard = provider.transcribe(model=model, audio=file_store.read(handoff.audio))
            finally:
                TRANSCRIBING_FOR.reset(transcription)
        if not heard.words and not allow_empty:
            raise ValueError(f"{provider.name} heard no words in the audio")
        return _Made(
            result=heard,
            output=transcription_output(heard),
            bill=_Bill(
                audio_seconds=heard.audio_seconds,
                cost_usd=catalog.transcription_cost_usd(model, heard.audio_seconds),
            ),
        )

    return _recorded(job, purpose, model, provider.name, handoff, hear)


def transcription_output(heard: Transcription) -> dict[str, Any]:
    """A transcription as its model call records it."""
    return {
        "text": heard.text,
        "words": [{"text": w.text, "start": w.start, "end": w.end} for w in heard.words],
        "audio_seconds": heard.audio_seconds,
    }


def transcription_from(output: dict[str, Any]) -> Transcription:
    """The transcription a model call recorded, so one paid for isn't paid for again."""
    return Transcription(
        text=output["text"],
        words=tuple(Word(**word) for word in output["words"]),
        audio_seconds=output["audio_seconds"],
    )


def submit_broll_clip(
    *,
    job: Job | None,
    purpose: str,
    starting_picture_key: str | None,
    end_picture_key: str | None = None,
    example_picture_keys: Sequence[str],
    seconds: int,
    prompt: str,
    reference_videos: Sequence[ReferenceVideo] = (),
    prompt_enhancement: bool,
) -> str:
    """Ask for a B-roll clip, with no sound, of `seconds` whole seconds as `prompt` says:
    from a starting picture, its first frame, or from example pictures, never both, each given
    by its key in the file store. This is what is paid for: every second of it. Returns the
    clip's id, to collect it with once it's made."""
    before_paying(purpose)
    handoff = BrollClipHandoff(
        starting_picture=starting_picture_key,
        end_picture=end_picture_key,
        example_pictures=list(example_picture_keys),
        reference_videos=list(reference_videos),
        prompt_enhancement=prompt_enhancement,
        seconds=seconds,
        prompt=prompt,
    )
    model = catalog.MODEL_FOR_PURPOSE[purpose]
    provider = cast(BrollClipProvider, _clips(model))

    def submit() -> _Made[str]:
        video_id = provider.submit_broll(
            starting_picture=None
            if handoff.starting_picture is None
            else file_store.read(handoff.starting_picture),
            end_picture=None
            if handoff.end_picture is None
            else file_store.read(handoff.end_picture),
            example_pictures=[file_store.read(key) for key in handoff.example_pictures],
            seconds=handoff.seconds,
            prompt=handoff.prompt,
            reference_videos=[
                LoadedPiece(data=file_store.read(piece.file), media_type="video/mp4", piece=piece)
                for piece in handoff.reference_videos
            ],
            prompt_enhancement=handoff.prompt_enhancement,
        )
        # Each second of reference video sent costs what a second made does (spec #210,
        # Further Notes: 0.4 credits a second), and each example picture past the free ones
        # 0.2 credits.
        sent = sum(piece.seconds for piece in handoff.reference_videos)
        return _Made(
            result=video_id,
            output={"video_id": video_id},
            bill=_Bill(
                video_seconds=handoff.seconds,
                cost_usd=catalog.video_cost_usd(model, handoff.seconds + sent)
                + catalog.example_pictures_cost_usd(
                    model, len(handoff.example_pictures), FREE_EXAMPLE_PICTURES
                ),
            ),
        )

    return _recorded(job, purpose, model, provider.name, handoff, submit, paid_work=True)


def collect_clip(
    *,
    job: Job | None,
    purpose: str,
    video_id: str,
    when_slow: Callable[[], None] = lambda: None,
) -> str:
    """Wait for the clip asked for as `video_id` to be made, then keep it. Costs nothing: the
    clip was paid for when it was asked for, so it is waited for however long it takes, and
    `when_slow` is called once it has taken CLIP_SLOW_AFTER_SECONDS. Raises ClipFailed if it
    can't be made, and never asks for it again, which would pay for it twice. Returns the
    clip's key in the file store."""
    handoff = ClipCollectHandoff(video_id=video_id)
    model = catalog.MODEL_FOR_PURPOSE[purpose]
    provider = _clips(model)

    # Counted from the first look, not from each retry, and told of once across retries.
    waited_since = time.monotonic()
    told_slow = False

    def collect() -> _Made[str]:
        nonlocal told_slow
        while (made := provider.status(video_id=handoff.video_id)).state == "working":
            if (
                not told_slow
                and time.monotonic() - waited_since >= settings.CLIP_SLOW_AFTER_SECONDS
            ):
                when_slow()
                told_slow = True
            time.sleep(settings.CLIP_POLL_SECONDS)
        if made.state == "failed" or made.video_url is None:
            raise ClipFailed(made.error or "the video service gave no reason")
        # Fetched and kept at once: the link to it only works for a while.
        key = file_store.save("clip.mp4", provider.download(url=made.video_url))
        return _Made(result=key, output={"file": key}, bill=_Bill(cost_usd=Decimal(0)))

    return _recorded(job, purpose, model, provider.name, handoff, collect)


@dataclass(frozen=True)
class SavedMusic:
    file: str
    seconds: float


def make_music(*, job: Job | None, purpose: str, prompt: str, seconds: int) -> SavedMusic:
    """Make music from the brief and keep the whole track: the music model writes a whole
    song whatever length is asked, and the ad ends on that song's own ending (#1180)."""
    from jobs import assembly

    handoff = MusicHandoff(prompt=prompt, seconds=seconds)
    model = catalog.MODEL_FOR_PURPOSE[purpose]
    provider = _music()

    def compose() -> _Made[SavedMusic]:
        music = provider.compose(model=model, prompt=handoff.prompt, seconds=handoff.seconds)
        # Lyria sends MP3. The offline provider supplies WAV.
        extension = ".wav" if music.startswith(b"RIFF") and music[8:12] == b"WAVE" else ".mp3"
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / f"track{extension}"
            source.write_bytes(music)
            track_seconds = assembly.seconds_of(source)
            key = file_store.save_file(f"{purpose}{extension}", source)
        return _Made(
            result=SavedMusic(key, track_seconds),
            output={"file": key, "seconds": track_seconds},
            bill=_Bill(
                audio_seconds=track_seconds,
                cost_usd=catalog.music_cost_usd(model),
            ),
        )

    return _recorded(job, purpose, model, provider.name, handoff, compose)


def relight_picture(*, job: Job | None, purpose: str, prompt: str, picture: str) -> str:
    """Have a model relight the picture whose key in the file store is `picture`, as `prompt`
    says. Asked once: neither a failure nor a refusal is asked again. Returns the relit
    picture's key in the file store."""
    before_paying(purpose)
    handoff = RelightHandoff(prompt=prompt, picture=picture)
    model = catalog.MODEL_FOR_PURPOSE[purpose]
    provider = _relighter()

    def relight() -> _Made[str]:
        relit = provider.relight(
            model=model, prompt=handoff.prompt, picture=file_store.read(handoff.picture)
        )
        key = file_store.save("relight-answer-1.png", relit)
        return _Made(
            result=key, output={"file": key}, bill=_Bill(cost_usd=catalog.relight_cost_usd(model))
        )

    return _recorded(
        job, purpose, model, provider.name, handoff, relight, remake=False, retry=False
    )


def swap_face(*, job: Job, purpose: str, face: str, picture: str, mask: str, prompt: str) -> str:
    """Redraw a head through the mask, reusing a paid answer if the worker stopped."""
    handoff = FaceSwapHandoff(face=face, picture=picture, mask=mask, prompt=prompt)
    earlier = (
        ModelCall.objects.filter(
            job__product_id=job.product_id,
            purpose=purpose,
            handoff__face=face,
            handoff__picture=picture,
        )
        .order_by("-pk")
        .first()
    )
    if earlier is not None:
        if (
            earlier.outcome == ModelCall.Outcome.SUCCEEDED
            and earlier.output
            and earlier.handoff["mask"] == mask
        ):
            return str(earlier.output["file"])
        if earlier.outcome == ModelCall.Outcome.STARTED:
            raise FaceSwapFailed("the earlier paid head edit could not be confirmed")
        raise FaceSwapFailed("a previous head edit for this picture and portrait could not be used")
    before_paying(purpose)
    model = catalog.MODEL_FOR_PURPOSE[purpose]
    provider = _face_swapper()

    def swap() -> _Made[str]:
        output = provider.swap_face(
            model=model,
            face=_upright(file_store.read(face)),
            picture=_upright(file_store.read(picture)),
            mask=file_store.read(mask),
            prompt=prompt,
        )
        key = file_store.save("customer-head-answer.png", output)
        return _Made(
            result=key,
            output={"file": key},
            bill=_Bill(cost_usd=catalog.face_swap_cost_usd(model)),
        )

    return _recorded(
        job,
        purpose,
        model,
        provider.name,
        handoff,
        swap,
        remake=False,
        retry=False,
        save_intent=True,
    )


@dataclass(frozen=True)
class _Bill:
    """What one call was billed for."""

    cost_usd: Decimal
    input_tokens: int | None = None
    output_tokens: int | None = None
    characters: int | None = None
    audio_seconds: float | None = None
    video_seconds: float | None = None
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    cache_end: str = ""


def _producer_usage(
    purpose: str, input_tokens: int | None, read: int, written: int, cache_end: str
) -> dict[str, int | str]:
    if purpose not in {"produce", "summarize_producer"} or input_tokens is None:
        return {}
    return {
        "fresh_input_tokens": input_tokens - read - written,
        "cache_read_input_tokens": read,
        "cache_write_input_tokens": written,
        "cache_end": cache_end,
    }


@dataclass(frozen=True)
class _Made[Result]:
    """What one call made, what to record as its output, and what it was billed for."""

    result: Result
    output: dict[str, Any]
    bill: _Bill
    decision: str = ""
    reason: str = ""


@lru_cache(maxsize=256)
def _built_schema(arguments: type[BaseModel]) -> dict[str, Any]:
    return arguments.model_json_schema()


def _arguments_schema(arguments: type[BaseModel]) -> dict[str, Any]:
    """A tool's arguments' JSON schema. Built once per tool: building it again on every turn
    of every agent took a tenth of a turn's time. Each caller gets its own copy."""
    return copy.deepcopy(_built_schema(arguments))


@dataclass(frozen=True)
class _Told:
    """What a model is told beside its handoff: its instructions, and any tools offered."""

    instructions: str
    tools: tuple[ToolSpec, ...] = ()

    def listed(self) -> dict[str, Any]:
        """As it is stored and traced: the instructions, and each tool's name, description
        and arguments' JSON schema."""
        return {
            "instructions": self.instructions,
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": _arguments_schema(tool.arguments),
                }
                for tool in self.tools
            ],
        }


def _system_prompt(session_id: Any, purpose: str, told: _Told | None) -> SystemPrompt | None:
    """The session's stored system prompt for `purpose` with exactly what `told` holds: the
    one kept already, or else a new one. None for a call told nothing beside its handoff."""
    if told is None or not (told.instructions or told.tools):
        return None
    listed = told.listed()
    digest = hashlib.sha256(json.dumps(listed, sort_keys=True).encode()).hexdigest()
    # Calls made at once, as a judge's asks, find the one row the first of them made.
    kept, _ = SystemPrompt.objects.get_or_create(
        session_id=session_id, purpose=purpose, digest=digest, defaults=listed
    )
    return kept


def _gpt_producer_call(purpose: str, model: str) -> bool:
    return purpose in {"produce", "summarize_producer"} and model.startswith("gpt-")


def _azure_refused_input_picture(error: BlockedBySafetyFilter) -> bool:
    return not error.of_what_was_made and _AZURE_PICTURE_REFUSAL in str(error).lower()


def _text_recorded[Result](
    job: Job | None,
    purpose: str,
    model: str,
    provider: str,
    handoff: Handoff,
    make: Callable[[bool], _Made[Result]],
    images: list[dict[str, str]],
    *,
    session: Session | None = None,
    told: _Told,
    single_attempt: bool = False,
    retry_on_safety_filter: bool = True,
    save_intent: bool = False,
    on_recorded: Callable[[ModelCall], None] | None = None,
    on_compaction_room: Callable[[], tuple[Handoff, list[dict[str, str]]]] | None = None,
) -> Result:
    """Record a text attempt, with separate bills for Azure and OpenAI.

    Azure's first safety refusal reaches us before the blocked-answer remakes. A GPT
    Producer can also move to OpenAI until its work is done after an Azure outage, or stay
    there after Azure refuses a shop's picture.
    """
    from chat.models import Session

    routes = _text_routes.get()
    if routes is None:
        routes = set()
    on_azure = settings.OPENAI_TEXT_ON_AZURE
    producer = (
        session if not single_attempt and on_azure and _gpt_producer_call(purpose, model) else None
    )
    has_backup = bool(
        producer is not None and settings.OPENAI_FALLBACK_TO_DIRECT and settings.OPENAI_PICTURES_KEY
    )

    def ask(
        direct: bool, *, once: bool = False, save_on_success: Callable[[], None] | None = None
    ) -> Result:
        nonlocal handoff, images, on_compaction_room

        def record() -> Result:
            return _recorded(
                job,
                purpose,
                model,
                "openai" if direct else AZURE_TEXT if on_azure else provider,
                handoff,
                lambda: make(direct),
                images,
                session=session,
                told=told,
                remake=(
                    not (single_attempt or once)
                    and retry_on_safety_filter
                    and (direct or not on_azure)
                ),
                retry=not (single_attempt or once),
                save_intent=save_intent,
                on_recorded=on_recorded,
                retry_delays=_AZURE_PRODUCER_RETRY_DELAYS if has_backup and not direct else None,
                save_on_success=save_on_success,
            )

        try:
            return record()
        except CompactionNeedsPictureRoom:
            if on_compaction_room is None:
                raise
            # The other service retained more pictures. Re-render before recording
            # the smaller request, on this same route and with the same move callback.
            handoff, images = on_compaction_room()
            on_compaction_room = None
            return record()

    if producer is not None:
        route = (
            Session.objects.filter(pk=producer.pk)
            .values_list("openai_producer_route", flat=True)
            .get()
        )
        if route == Session.OpenAIProducerRoute.AZURE_PICTURE or (
            route == Session.OpenAIProducerRoute.AZURE_DOWN and has_backup
        ):
            return ask(True)
    can_retry_refusal = not single_attempt and retry_on_safety_filter and on_azure
    if can_retry_refusal and (
        purpose in routes
        or _text_already_fell_back(
            purpose, session, handoff, ignore_azure_picture_refusals=producer is not None
        )
    ):
        routes.add(purpose)
        return ask(True)
    try:
        return ask(False)
    except OutsideServiceDown as azure_error:
        if producer is None or not has_backup:
            raise
        try:
            return ask(
                True,
                once=True,
                save_on_success=partial(_move_during_azure_outage, producer, azure_error),
            )
        except Exception as direct_error:
            logger.warning("OpenAI's backup failed for chat %s", producer.pk, exc_info=direct_error)
            raise azure_error from azure_error.__cause__
    except BlockedBySafetyFilter as error:
        if not can_retry_refusal:
            raise
        if producer is not None and _azure_refused_input_picture(error):
            if _staff_chat(producer):
                raise  # The Producer's ordinary picture retry leaves it out on Azure.
            return ask(
                True,
                save_on_success=partial(
                    _move_after_azure_picture_refusal, producer, job, purpose, handoff, error
                ),
            )
        routes.add(purpose)
        _say_text_on_openai(job, session, purpose, handoff, error)
        return ask(True)


def _keep_openai_route(session: Session, route: Session.OpenAIProducerRoute) -> bool:
    """Keep a new route once. A permanent picture move wins over an outage move."""
    from chat.models import Session

    chat = Session.objects.filter(pk=session.pk)
    eligible = (
        chat.filter(openai_producer_route="")
        if route == Session.OpenAIProducerRoute.AZURE_DOWN
        else chat.exclude(openai_producer_route=route)
    )
    return bool(eligible.update(openai_producer_route=route))


def _move_during_azure_outage(session: Session, error: OutsideServiceDown) -> None:
    from accounts.emails import send_to_staff
    from chat.models import Message, Session
    from jobs import notices

    if not _keep_openai_route(session, Session.OpenAIProducerRoute.AZURE_DOWN):
        return
    notices.record(
        session,
        notices.AZURE_OPENAI_DOWN,
        f"Azure OpenAI was down, so this chat moved to OpenAI's own API: {error}",
        Message.Level.PROBLEM,
    )
    owner = session.owner
    transaction.on_commit(
        partial(
            send_to_staff,
            subject="Azure OpenAI is down: a chat moved to OpenAI's own API",
            lines=[
                f"Chat: {session.name or 'New chat'} ({session.pk})",
                f"Owner: {owner.email if owner is not None else '(no owner)'}",
                f"When: {timezone.now().isoformat()}",
                f"Azure error: {error}",
            ],
        ),
        robust=True,
    )


def _move_after_azure_picture_refusal(
    session: Session, job: Job | None, purpose: str, handoff: Handoff, error: BlockedBySafetyFilter
) -> None:
    from chat.models import Session

    if _keep_openai_route(session, Session.OpenAIProducerRoute.AZURE_PICTURE):
        _say_text_on_openai(job, session, purpose, handoff, error, moved_chat=True)


def _text_already_fell_back(
    purpose: str,
    session: Session | None,
    handoff: Handoff,
    *,
    ignore_azure_picture_refusals: bool = False,
) -> bool:
    """Restore the same step's route from its records after a worker restart or turn retry.

    A tool's work lasts for its checkpoint. An agent's refused turn lasts until it answers
    or the owner writes again; delayed producer retries keep that same route.
    """
    tool = _running_tool.get()
    calls = ModelCall.objects.filter(purpose=purpose)
    # Several page photos can be checked within one tool, each with its own safety route.
    if purpose in {"note_face", "label_photo"}:
        calls = calls.filter(handoff=handoff.model_dump(mode="json"))
    # Scene turns have their own checkpoint even though their session and purpose match.
    # One scene's refused turn must not send another scene straight to OpenAI.
    if tool is not None:
        calls = calls.filter(tool_call=tool)
    if session is not None:
        calls = calls.filter(session=session)
        last_answer = calls.filter(outcome=ModelCall.Outcome.SUCCEEDED).last()
        if last_answer is not None:
            calls = calls.filter(created_at__gt=last_answer.created_at)
        owner_message = session.messages.filter(role="user").last()
        if owner_message is not None:
            calls = calls.filter(created_at__gt=owner_message.created_at)
    elif tool is None:
        return False
    refused = calls.filter(
        provider=AZURE_TEXT, error__startswith=f"{BlockedBySafetyFilter.__name__}:"
    )
    if ignore_azure_picture_refusals:
        # A picture refusal may still need the staff picture retry. For a shop, the
        # persistent route claims the move only after an answer from OpenAI.
        refused = refused.exclude(output__contains={_AZURE_INPUT_PICTURE_FLAG: True})
    return refused.exists()


def _say_text_on_openai(
    job: Job | None,
    session: Session | None,
    purpose: str,
    handoff: Handoff,
    error: BlockedBySafetyFilter,
    *,
    moved_chat: bool = False,
) -> None:
    from chat.models import Message
    from jobs import notices

    tool = _running_tool.get()
    scene = getattr(handoff, "scene", None)
    if not isinstance(scene, int):
        scene = tool.arguments.get("scene") if tool is not None else None
    if scene is None and tool is not None and tool.agent_fix is not None:
        scene = tool.agent_fix.step.scene.number
    where = f", scene {scene}" if scene is not None else ""
    stage = "answer" if error.of_what_was_made else "input"
    route = (
        "The chat moved to the same model on OpenAI's own API."
        if moved_chat
        else "The same request is being sent to the same model on OpenAI's own API."
    )
    text = f"Azure's safety filter refused the {stage} for {purpose}{where}: {error}. {route}"
    if job is None and tool is not None:
        job = tool.job
    if job is not None:
        notices.post_notice(job, notices.TEXT_ON_OPENAI, text, Message.Level.PROBLEM, scene=scene)
    else:
        notice_session = session if session is not None else tool.session if tool else None
        if notice_session is None:
            from adforge import monitoring

            monitoring.failed(notices.TEXT_ON_OPENAI.name, text)
            return
        notices.record(
            notice_session,
            notices.TEXT_ON_OPENAI,
            text,
            Message.Level.PROBLEM,
            scene=scene,
        )


def _recorded[Result](
    job: Job | None,
    purpose: str,
    model: str,
    provider: str,
    handoff: Handoff,
    make: Callable[[], _Made[Result]],
    images: list[dict[str, str]] | None = None,
    session: Session | None = None,
    told: _Told | None = None,
    remake: bool = True,
    retry: bool = True,
    save_intent: bool = False,
    paid_work: bool = False,
    on_recorded: Callable[[ModelCall], None] | None = None,
    retry_delays: Sequence[float] | None = None,
    save_on_success: Callable[[], None] | None = None,
) -> Result:
    """Run `make` with retries, recording every attempt: what was called, what it cost, how
    long it took, whether it worked, and any judgement, and what the model was `told` beside
    its handoff, by the session's stored system prompt. Each is recorded against the session
    it was for: the one given, or else the tool call's or the job's. `save_on_success`
    saves any linked work in the successful call's transaction, after the provider returns."""
    tool_call = _running_tool.get()
    if session is None and tool_call is not None:
        session = tool_call.session
    session_id = session.pk if session else job.session_id if job else None
    system_prompt = _system_prompt(session_id, purpose, told)
    recorded: dict[str, Any] = {
        "session_id": session_id,
        "job": job,
        "tool_call": tool_call,
        "purpose": purpose,
        "system_prompt": system_prompt,
        "provider": provider,
        "model": model,
        "handoff": handoff.model_dump(mode="json"),
        "images": images or [],
    }
    attempts = 0

    shown = _files_in_trace(handoff, images, provider)

    def attempt() -> Result:
        nonlocal attempts
        attempts += 1
        with (
            call_observer.attempt(purpose, model, provider, handoff),
            tracing.model_call(
                purpose,
                model=model,
                told=_told_in_trace(system_prompt),
                handoff=recorded["handoff"],
                shown=shown,
            ) as traced,
        ):
            started = time.monotonic()
            intent = (
                ModelCall.objects.create(
                    **recorded, attempt=attempts, outcome=ModelCall.Outcome.STARTED, duration_ms=0
                )
                if save_intent
                else None
            )

            def keep_attempt(**outcome: Any) -> ModelCall:
                if intent is None:
                    return ModelCall.objects.create(**recorded, attempt=attempts, **outcome)
                for field, value in outcome.items():
                    setattr(intent, field, value)
                intent.save(update_fields=outcome.keys())
                return intent

            def tell_observers(kept: ModelCall) -> None:
                call_observer.recorded(kept)
                if on_recorded is not None:
                    on_recorded(kept)

            try:
                made = make()
            except Exception as error:
                # An unusable answer, or a turn the safety filter refused once written, was
                # still billed, so its cost is recorded like any other.
                billed = _billed_tokens(error)
                failed_output = {}
                usage = {}
                cost: Decimal | None
                if isinstance(error, UnusableReply):
                    cost = catalog.cost_usd(
                        model,
                        error.input_tokens,
                        error.output_tokens,
                        cached_tokens=error.cached_tokens,
                        cache_write_tokens=error.cache_write_tokens,
                    )
                    usage = _producer_usage(
                        purpose,
                        error.input_tokens,
                        error.cached_tokens,
                        error.cache_write_tokens,
                        error.cache_end,
                    )
                    if error.thinking_mismatches is not None:
                        failed_output = {
                            "output": {"thinking_mismatches": error.thinking_mismatches}
                        }
                elif (
                    isinstance(error, BlockedBySafetyFilter)
                    and billed is not None
                    and _gpt_producer_call(purpose, model)
                ):
                    cost = catalog.cost_usd(
                        model,
                        *billed,
                        cached_tokens=error.cached_tokens,
                        cache_write_tokens=error.cache_write_tokens,
                    )
                    usage = _producer_usage(
                        purpose,
                        billed[0],
                        error.cached_tokens,
                        error.cache_write_tokens,
                        error.cache_end,
                    )
                else:
                    cost = catalog.cost_usd(model, *billed) if billed else None
                if isinstance(error, UnusableReply | BlockedBySafetyFilter) and cost is not None:
                    cost += catalog.web_search_cost_usd(error.web_searches)
                if (
                    provider == AZURE_TEXT
                    and _gpt_producer_call(purpose, model)
                    and isinstance(error, BlockedBySafetyFilter)
                    and _azure_refused_input_picture(error)
                ):
                    failed_output = {"output": {_AZURE_INPUT_PICTURE_FLAG: True}}
                if (
                    save_intent
                    and isinstance(handoff, PictureEditHandoff)
                    and isinstance(error, BlockedBySafetyFilter)
                    and "owner_part_repair" in handoff.details
                ):
                    failed_output = {"output": {"safety_refused_output": error.of_what_was_made}}
                if isinstance(error, MusicRequestFailed) and error.billable_units is not None:
                    cost = catalog.music_cost_usd(model) * error.billable_units
                if isinstance(error, RelightFailed) and error.billable_units is not None:
                    cost = catalog.relight_cost_usd(model) * error.billable_units
                if isinstance(error, FaceSwapFailed) and error.billable_units is not None:
                    cost = catalog.face_swap_cost_usd(model) * error.billable_units
                failed_call = keep_attempt(
                    outcome=ModelCall.Outcome.FAILED,
                    error=f"{type(error).__name__}: {error}",
                    input_tokens=billed[0] if billed else None,
                    output_tokens=billed[1] if billed else None,
                    cost_usd=cost,
                    duration_ms=_elapsed_ms(started),
                    **failed_output,
                    **usage,
                )
                _send_to_trace(traced, failed_call)
                # A picture refused for money has its own notice (_picture_made).
                if isinstance(error, RefusedForMoney) and error.service:
                    _say_out_of_money(job, session, error.service, error, provider)
                tell_observers(failed_call)
                raise
            # A worker can stop as soon as the paid answer is visible for replay. Save
            # the route change with that answer so a replay also has the right next route.
            with transaction.atomic() if save_on_success is not None else nullcontext():
                kept_call = keep_attempt(
                    output=made.output,
                    outcome=ModelCall.Outcome.SUCCEEDED,
                    input_tokens=made.bill.input_tokens,
                    output_tokens=made.bill.output_tokens,
                    characters=made.bill.characters,
                    audio_seconds=made.bill.audio_seconds,
                    video_seconds=made.bill.video_seconds,
                    cost_usd=made.bill.cost_usd,
                    duration_ms=_elapsed_ms(started),
                    decision=made.decision,
                    reason=made.reason,
                    **_producer_usage(
                        purpose,
                        made.bill.input_tokens,
                        made.bill.cached_tokens,
                        made.bill.cache_write_tokens,
                        made.bill.cache_end,
                    ),
                )
                if save_on_success is not None:
                    save_on_success()
            _send_to_trace(traced, kept_call)
            tell_observers(kept_call)
            return made.result

    def make_attempt() -> Result:
        return with_retries(attempt, delays=retry_delays) if retry else attempt()

    try:
        if not remake:
            return make_attempt()
        # A new picture or clip made past the filter is a new paid request.
        return _remade_past_the_filter(
            make_attempt, (lambda: before_paying(purpose)) if paid_work else lambda: None
        )
    except OutsideServiceDown as error:
        if not retry:
            raise
        raise OutsideServiceDown(
            f"The model provider was still down after {attempts} tries: {error}"
        ) from error


# How many more times what a model made is made again when the safety filter refuses it once
# made (spec round-7-other-reds section 3): in round 7 a fresh picture passed every time.
REMAKES_AFTER_A_REFUSAL = 2


def _remade_past_the_filter[Result](
    make: Callable[[], Result], before_remaking: Callable[[], None] = lambda: None
) -> Result:
    """What `make` makes, made again up to REMAKES_AFTER_A_REFUSAL more times while the
    safety filter refuses what the model made, as each new try makes something new, each
    after `before_remaking` lets it. A refusal of what was sent comes again each time, so
    it goes straight up."""
    for _ in range(REMAKES_AFTER_A_REFUSAL):
        try:
            return make()
        except BlockedBySafetyFilter as refused:
            if not refused.of_what_was_made:
                raise
        before_remaking()
    return make()


def _billed_tokens(error: Exception) -> tuple[int, int] | None:
    """The tokens in and out a failed call was billed for, when its error says."""
    if isinstance(error, UnusableReply):
        return error.input_tokens, error.output_tokens
    if isinstance(error, BlockedBySafetyFilter) and error.input_tokens is not None:
        return error.input_tokens, error.output_tokens or 0
    return None


def _files_in_trace(
    handoff: Handoff, images: list[dict[str, str]] | None, provider: str
) -> list[str]:
    """Files to embed in the trace, by their keys."""
    if isinstance(handoff, TurnHandoff) and provider == "anthropic":
        # Its handoff already lists the labels and keys. Tracing the media would read the
        # pictures again even when Claude has them by file id.
        return []
    given = [image["key"] for image in images or []]
    if isinstance(handoff, PictureEditHandoff):
        given += handoff.pictures
    if isinstance(handoff, FaceSwapHandoff):
        given += [handoff.picture, handoff.face, handoff.mask]
    if isinstance(handoff, TranscriptionHandoff):
        given.append(handoff.audio)
    if isinstance(handoff, BrollClipHandoff):
        given += (
            [handoff.starting_picture] if handoff.starting_picture else handoff.example_pictures
        )
        given += [piece.file for piece in handoff.reference_videos]
    return given


def _told_in_trace(system_prompt: SystemPrompt | None) -> dict[str, Any]:
    """What a call was told beside its handoff, as its trace shows it: the instructions, and
    the tools when it was offered any."""
    if system_prompt is None:
        return {}
    tools = {"tools": system_prompt.tools} if system_prompt.tools else {}
    return {"instructions": system_prompt.instructions, **tools}


# Each judge's verdicts, sent to Langfuse as scores on its call (spec #247 point 16), by its
# purpose: each score's name, after what it measures, and where its verdict is in the judge's
# answer. A verdict an answer does not hold is no score.
VERDICT_SCORES: dict[str, dict[str, tuple[str, ...]]] = {
    "check_starting_picture": {"starting_picture_real": ()},
    "check_cut_out": {"cut_out_alone_and_unchanged": ()},
    "check_made_picture": {"made_picture_as_meant_and_unchanged": ()},
    "check_part_picture": {"part_picture_as_said": ()},
    "check_clip_product": {"clip_matches_product": ()},
    "check_clip_references": {"references_enough": ()},
}
# The verdicts that find nothing wrong; any other tags the call's trace as a failure. A
# judge's new verdict word is sorted by hand (test_traces checks each one is).
PASSING_VERDICTS = frozenset({"pass", "enough", "not_checked"})
# Where a judge's answer says what is wrong, beside its verdict: the score's comment.
_WHAT_IS_WRONG = ("problem", "fault", "still_wrong", "references_never_show")


def _scores(purpose: str, output: Any) -> list[tuple[str, str, str | None]]:
    """The scores a judge's answer gives, each its name, its verdict and what is wrong."""
    scores = []
    for name, path in VERDICT_SCORES.get(purpose, {}).items():
        said = output
        for key in path:
            said = said.get(key) if isinstance(said, dict) else None
        if not isinstance(said, dict) or not isinstance(said.get("verdict"), str):
            continue
        wrong = next((said[key] for key in _WHAT_IS_WRONG if said.get(key)), None)
        scores.append((name, said["verdict"], wrong))
    return scores


def _send_to_trace(traced: tracing.Traced, call: ModelCall) -> None:
    """Send what a model call's record holds to its trace, and any verdicts in it as scores
    on it."""
    made = call.output.get("file") if isinstance(call.output, dict) else None
    measured = {
        "characters": call.characters,
        "audio_seconds": call.audio_seconds,
        "video_seconds": call.video_seconds,
    }
    output = call.output
    if isinstance(output, dict) and call.purpose == "produce" and "reasoning_items" in output:
        output = {key: value for key, value in output.items() if key != "reasoning_items"}
    traced.made(
        output=output,
        files=[made] if isinstance(made, str) else [],
        input_tokens=call.input_tokens,
        output_tokens=call.output_tokens,
        cost_usd=call.cost_usd,
        error=call.error,
        metadata={
            "provider": call.provider,
            "attempt": call.attempt,
            "outcome": call.outcome,
            "decision": call.decision,
            "reason": call.reason,
            "duration_ms": call.duration_ms,
            **{name: value for name, value in measured.items() if value is not None},
        },
    )
    scores = _scores(call.purpose, call.output)
    for name, verdict, wrong in scores:
        traced.score(name, verdict, comment=wrong)
    # So one filter finds every ad with a clip or picture a judge failed or wasn't sure of.
    judged = "clip" if call.purpose.startswith("check_clip_") else "picture"
    tags = {
        f"{judged}-{'unsure' if verdict == 'unsure' else 'fail'}"
        for _, verdict, _ in scores
        if verdict not in PASSING_VERDICTS
    }
    if tags:
        traced.tag_trace(sorted(tags))


def _answered_before(
    handoff: Handoff,
    *,
    purpose: str,
    session: Session | None = None,
    job: Job | None = None,
    tool: ToolCall | None = None,
    images: list[dict[str, str]] | None = None,
    images_may_move: bool = False,
    since: datetime | None = None,
    pk: int | None = None,
) -> dict[str, Any] | None:
    """What a call for `purpose` answered when handed exactly `handoff` (an agent's turn: its
    conversation and tools, whatever the status note a turn taken before #1426 was given) and
    shown exactly
    `images`, or any images with `images_may_move`, if one was paid for. Every call is recorded
    as soon as it succeeds, so an answer a worker stopped before it could keep is handed back
    rather than paid for again."""
    dumped = handoff.model_dump(mode="json")
    calls = ModelCall.objects.filter(purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED)
    if pk is not None:
        calls = calls.filter(pk=pk)
    if isinstance(handoff, TurnHandoff):
        # A turn is the one taken with the same conversation and tools. One taken before
        # #1426 was also given a status note, built from rows that work running in the
        # background changed meanwhile.
        calls = calls.filter(
            handoff__conversation=dumped["conversation"], handoff__tools=dumped["tools"]
        )
    else:
        calls = calls.filter(handoff=dumped)
    if not images_may_move:
        calls = calls.filter(images=images or [])
    if session is not None:
        calls = calls.filter(session=session)
    if since is not None:
        calls = calls.filter(created_at__gte=since)
    if job is not None:
        calls = calls.filter(job=job)
    if tool is not None:
        calls = calls.filter(tool_call=tool)
    answered = calls.last()
    if answered is None:
        return None
    tracing.answered_from_record(
        purpose,
        model=answered.model,
        told=_told_in_trace(answered.system_prompt),
        handoff=answered.handoff,
        shown=_files_in_trace(handoff, images, answered.provider),
        output=answered.output,
    )
    return answered.output


def _picture_extension(data: bytes) -> str:
    """The file extension for a drawn picture, judged by what the bytes hold."""
    try:
        with PIL.Image.open(io.BytesIO(data)) as picture:
            file_format = picture.format or ""
    except (OSError, PIL.Image.DecompressionBombError) as error:
        raise UnreadableImage("The drawn picture can't be opened as a picture") from error
    if PIL.Image.MIME.get(file_format, "") not in IMAGE_TYPES:
        raise UnreadableImage(f"The drawn picture is {file_format or 'an unknown format'}")
    return file_format.lower()


def check_readable(image: Image) -> None:
    """Raise UnreadableImage if `image` can't be shown to a model."""
    _load(image)


def _load(image: Image, *, full_size: bool = False) -> LoadedImage:
    """Read an image, normally shrunk to fit the model. The stored file is unchanged."""
    content = file_store.read(image.key)
    if not full_size:
        return shrunk_image(image, content)
    media_type, data = _shrink(image, content, max_side=None)
    return LoadedImage(label=image.label, key=image.key, media_type=media_type, data=data)


def load_for_claude(image: Image) -> LoadedImage:
    """`image` as Claude is sent it. On Bedrock, where every request carries all of a chat's
    pictures, that is its sent copy (`_sent_copy`); Claude's own API is sent an upload of
    the shrunk picture."""
    from .anthropic_adapter import sends_pictures_inline

    return _sent_copy(image) if sends_pictures_inline() else _load(image)


# A picture's sent copy is kept as `sent-<hash of its stored bytes>.jpg` at the file store's
# top level, where the nightly clean-up (`jobs.tasks.delete_old_sent_pictures`) finds it.
_SENT_COPY_PREFIX = "sent-"
_SENT_COPY_HASH_LENGTH = 40
SENT_COPY_NAMES = re.compile(rf"{_SENT_COPY_PREFIX}[0-9a-f]{{{_SENT_COPY_HASH_LENGTH}}}\.jpg")
SENT_COPY_DAYS = 7


def _sent_copy(image: Image) -> LoadedImage:
    """`image` shrunk and as JPEG, exactly as a Bedrock request carries it, made once and
    kept beside the media, so every worker process reads it instead of making it again before
    every turn: a chat shows the same pictures on every turn, and remaking them took ~0.3 s
    a picture, 14 s a turn (Dec 16 2026). It is named by the stored bytes, not the key: a
    key freed by a clean-up can be taken by a new picture. The same bytes give the same copy
    on every turn, as Claude's cache needs; a copy the clean-up deleted is made again."""
    content = file_store.read(image.key)
    digest = hashlib.sha256(content).hexdigest()[:_SENT_COPY_HASH_LENGTH]
    name = f"{_SENT_COPY_PREFIX}{digest}.jpg"
    data = file_store.read_if_kept(name)
    if data is None:
        from .anthropic_adapter import jpeg_sent

        data = jpeg_sent(shrunk_image(image, content))
        file_store.keep_as(name, data)
    return LoadedImage(label=image.label, key=image.key, media_type="image/jpeg", data=data)


def _sent_copy_ahead(job: Job | None, key: str) -> None:
    """On Bedrock, make a new drawing's sent copy now, so the first Claude turn that shows it
    waits for nothing. The drawing is already paid for and kept: a copy that fails is
    recorded and made later, when a turn first shows it."""
    from .anthropic_adapter import sends_pictures_inline

    if not sends_pictures_inline():
        return
    try:
        _sent_copy(Image(label=key, key=key))
    except Exception as error:
        logger.warning("The sent copy of %s wasn't made: %s", key, error)
        tool_call = _running_tool.get()
        session = tool_call.session if tool_call is not None else job.session if job else None
        if job is not None or session is not None:
            from chat.models import Message
            from jobs import notices

            told = job if job is not None else notices.product_for(session)  # type: ignore[arg-type]
            notices.post_notice(
                told,
                notices.SENT_COPY_NOT_MADE,
                f"The copy of {key} that Claude is sent wasn't made when it was drawn: {error}",
                Message.Level.PROBLEM,
            )


# Each picture's size inside a request, by its key: a stored key never changes its bytes.
_INLINE_SIZES_KEPT = 50_000
_inline_sizes: OrderedDict[str, int] = OrderedDict()


def inline_size(image: Image) -> int:
    """How many bytes `image` takes inside a request that carries its pictures, as sent."""
    with _shrunk_lock:
        size = _inline_sizes.get(image.key)
    if size is None:
        from .anthropic_adapter import inline_size as sent_size

        size = sent_size(load_for_claude(image))
        with _shrunk_lock:
            _inline_sizes[image.key] = size
            while len(_inline_sizes) > _INLINE_SIZES_KEPT:
                _inline_sizes.popitem(last=False)
    return size


# How many bytes of shrunk pictures each process keeps, newest used first. An agent is shown
# the same pictures on every turn of its conversation, and shrinking them again each time took
# most of a turn's time.
SHRUNK_PICTURES_KEPT_BYTES = 16 * 1024 * 1024
# Each picture's media type and shrunk bytes, by the hash of its stored bytes.
_shrunk_lately: OrderedDict[bytes, tuple[str, bytes]] = OrderedDict()
_shrunk_lock = threading.Lock()


def shrunk_image(image: Image, content: bytes) -> LoadedImage:
    """`content`, the bytes of `image`, shrunk to fit what the model looks at. Pictures shrunk
    lately are kept by their bytes, so a picture shown again isn't shrunk again."""
    digest = hashlib.sha256(content).digest()
    with _shrunk_lock:
        kept = _shrunk_lately.get(digest)
        if kept is not None:
            _shrunk_lately.move_to_end(digest)
    if kept is None:
        kept = _shrink(image, content)
        with _shrunk_lock:
            _shrunk_lately[digest] = kept
            held = sum(len(data) for _, data in _shrunk_lately.values())
            while held > SHRUNK_PICTURES_KEPT_BYTES and _shrunk_lately:
                _, (_, dropped) = _shrunk_lately.popitem(last=False)
                held -= len(dropped)
    media_type, data = kept
    return LoadedImage(label=image.label, key=image.key, media_type=media_type, data=data)


def _shrink(
    image: Image, content: bytes, *, max_side: int | None = MAX_IMAGE_SIDE
) -> tuple[str, bytes]:
    """`content`'s media type and upright bytes, optionally shrunk to fit the model."""
    try:
        with PIL.Image.open(io.BytesIO(content)) as picture:
            # Judged by what the file holds, not by its name.
            file_format = picture.format or ""
            media_type = PIL.Image.MIME.get(file_format, "")
            if media_type not in IMAGE_TYPES:
                raise UnreadableImage(
                    f"{image.label} ({image.key}) is {media_type or 'an unknown format'}, "
                    "which models can't read"
                )
            if max_side is not None:
                picture.thumbnail((max_side, max_side))
            elif picture.getexif().get(PIL.ExifTags.Base.Orientation, 1) == 1:
                return media_type, content
            # The copy drops the note a phone leaves saying which way is up, so turn it first.
            upright = PIL.ImageOps.exif_transpose(picture)
            shrunk = io.BytesIO()
            upright.save(shrunk, format=file_format)
    except (OSError, PIL.Image.DecompressionBombError) as error:
        raise UnreadableImage(
            f"{image.label} ({image.key}) can't be opened as a picture"
        ) from error
    return media_type, shrunk.getvalue()


def _shown(images: Sequence[Image]) -> list[dict[str, str]]:
    """Which images a call showed, by their keys: the bytes are already in the file store."""
    return [{"label": image.label, "key": image.key} for image in images]


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)
