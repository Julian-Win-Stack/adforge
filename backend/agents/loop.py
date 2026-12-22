"""The agent loop. An agent is a model with tools: it is given its conversation, asks for
tools, is given what they produced, and asks again, until it has nothing left to do and
replies. The same loop runs every agent, and nothing here says which tool comes when.

Nothing is kept in memory between turns. Each turn is rebuilt from the database, from what
was said and the checkpoint of every tool called, so a worker that stops halfway is
replaced by one that runs the loop again and carries on where the checkpoints say."""

import os
import inspect
import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache, partial
from typing import Any, ClassVar, Literal, cast
from urllib.parse import urlsplit

from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from adforge import tracing
from adforge.retry import OutsideServiceDown
from chat import marked_fix_pictures, messages
from chat.models import MarkedVideo, Message, Session
from chat.session_copy import running_steps, watching_page_videos
from gateway.gateway import (
    IMAGE_TYPE_NAMES,
    UnreadableImage,
    asking_again,
    charged_to,
    check_readable,
    last_turn_given,
    past_the_safety_filter,
    replay_turn,
    take_turn,
    text_step,
)
from gateway.models import ModelCall
from gateway.types import (
    AnswerBrokeItsRules,
    BlockedBySafetyFilter,
    ClipFailed,
    Happened,
    Image,
    NotSetUp,
    RefusedForMoney,
    Said,
    Shown,
    StepFinished,
    Summary,
    ToolInputSoFar,
    ToolSpec,
    ToolUse,
    Turn,
    UnusableReply,
    rules_broken,
)
from jobs import notices, page, product_card
from jobs.models import Job, Product, Scene, SceneStep
from jobs.notices import left_out_by_the_filter, post_notice
from jobs.picture_rules import with_picture_answer_detail
from jobs.presenter_words import presenter_words
from jobs.reference_photos import ReferencePhotoUnusable

from . import (
    card_words,
    cut,
    execution_boundary,
    fold,
    picture_budget,
    picture_room,
    producer_history,
)
from .models import AUTOMATIC_PAGE_CALL, RefusedPicture, SystemNote, ToolCall, step_agents

logger = logging.getLogger(__name__)


# What outside work is known to fail with, and says why well enough for the agent. Anything
# else is a bug, whose details go to the server log.
EXPECTED_FAILURES = (
    UnusableReply,
    OutsideServiceDown,
    UnreadableImage,
    ClipFailed,
    BlockedBySafetyFilter,
    ReferencePhotoUnusable,
    NotSetUp,
    RefusedForMoney,
)

# Why a picture refused for money failed: the account it was asked of is out of money, and
# nothing else could draw it: Azure's copy of the picture model isn't set up, or refused for
# money too (Julian 2026-10-29).
OUT_OF_MONEY = (
    "the AI service refused to draw it because our account there is out of money (its spend "
    "limit or quota is reached), and nothing else could draw it instead"
)


class Refused(Exception):
    """A tool won't do what it was asked, and has done nothing: it would break one of the
    rules, or what it works on doesn't exist yet. Says why, for the agent."""

    def record_after_rollback(self) -> None:
        """Record any notice that must survive the refusal's rollback."""


class Failed(Exception):
    """A tool tried what it was asked, and it failed: says why, for the agent. What the tool
    did before it failed, as a notice shown to the shop owner, stays."""


class RequiredStepBlocked(Exception):
    """Required ad work exhausted its safety-filter handling: end this run, without
    retrying the producer's turn or running any of its remaining tools."""

    def __init__(self, step: str, error: BlockedBySafetyFilter) -> None:
        self.step = step
        self.error = error
        super().__init__(f"{step}: {error}")


# How a tool's result begins when it couldn't do what it was asked: refused, having done
# nothing, or failed. Code and tests read them, so they stay.
REFUSED = "Refused:"
FAILED = "Failed:"
# Legacy question prefix, kept only for reading historical tool answers.
QUESTION = "Question:"

type AnswerKind = Literal["made", "cant", "question"]


@dataclass(frozen=True)
class ToolAnswer:
    """What a tool hands back to the agent (spec #247 point 6): the thing it made ("made"),
    "can't, because ..." with the reason ("cant"). Historical question rows remain readable.
    `text` is what the agent reads, as the tool call's row keeps it in its result, and the
    row's `answer` keeps the kind. Every tool's return, refusal and error is made one of
    these by the loop. A required step's exhausted safety block also ends the run."""

    kind: AnswerKind
    text: str
    pictures: Sequence[Image] = ()

    @classmethod
    def handed_back(cls, result: str | ToolResult) -> ToolAnswer:
        """What a tool's run handed back when it raised nothing: the thing it made. A tool
        says it can't by raising Refused or Failed, so the kind
        comes from what the tool did, never from how its words begin."""
        if isinstance(result, ToolResult):
            return cls("made", result.text, result.pictures)
        return cls("made", result)

    @classmethod
    def cant(cls, text: str) -> ToolAnswer:
        """A can't, `text` beginning REFUSED or FAILED and saying why."""
        return cls("cant", text)

    @staticmethod
    def kind_of(text: str) -> AnswerKind:
        """The kind of answer a result's words give, by how they begin: only for a row kept
        before its kind was."""
        if text.startswith((REFUSED, FAILED)):
            return "cant"
        if text.startswith(QUESTION):
            return "question"
        return "made"


@dataclass(frozen=True)
class ToolResult:
    """What a tool hands back when it has pictures to show: its words, and the pictures,
    each with the label code gave it, such as "Scene 2, starting picture, v1 first version".
    The agent is shown them, labelled, in this order, on its next turn."""

    text: str
    pictures: Sequence[Image]


class Tool(BaseModel):
    """One thing an agent can do. A subclass is one tool: its `name`, a docstring telling
    the model what it does, and fields for the arguments the model fills in."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: ClassVar[str]
    # A tool may advance this when a required box changes for an older saved call.
    form_version: ClassVar[int] = 0
    # Whether the agent's turn ends once the tool has done what it was asked:
    # the turn's other calls still run, and then the agent takes
    # no further turn until something new comes (spec #247 point 5).
    ends_the_turn: ClassVar[bool] = False
    # Whether it may run while the shop owner's pause holds (spec #247 point 14): only a tool
    # that spends nothing, such as one that reads what is there. Every
    # other tool of an agent that can be paused answers paused, so a new tool spends nothing
    # while paused unless it says it is free.
    runs_while_paused: ClassVar[bool] = False
    # Whether it may run while the work is on hold after a Pause (spec #1183) though not while
    # paused: a free change to the plan, so the producer can apply what the owner asked for
    # before it resumes. Only resume ends the hold for the tools that make things.
    runs_on_hold: ClassVar[bool] = False
    # Whether an exhausted safety-filter block makes the whole ad impossible (#628).
    # Optional work still hands its failure back for the agent to decide what to do.
    stops_ad_when_filter_blocks: ClassVar[bool] = False
    # Whether the model sends a call's input as it writes it (ToolSpec.streams_input).
    streams_input: ClassVar[bool] = False

    def run(self, call: ToolCall) -> str | ToolResult:
        """Do the work and say what happened. What it says is the result the agent is given,
        with any pictures it hands back."""
        raise NotImplementedError

    def while_working(self, call: ToolCall) -> AbstractContextManager[None]:
        """An optional scope for the work and the readability checks on its pictures."""
        return nullcontext()

    @classmethod
    def spec(cls, *, asks_why: bool = False) -> ToolSpec:
        """The tool as the agent's model is offered it: with a required `why` among its
        arguments when `asks_why`."""
        return ToolSpec(
            name=cls.name,
            description=inspect.cleandoc(cls.__doc__ or ""),
            arguments=_with_why(cls) if asks_why else cls,
            streams_input=cls.streams_input,
        )


# What the agent is asked to write in a call's `why` (spec #247 point 7).
WHY = (
    "One sentence: why you are making this call now, from what you know so far. It is kept "
    "with the call for the people who review your work; the tool doesn't read it."
)

NOT_ASKED = (
    "What does this ad need that this form did not ask? Write as much as you need about an "
    "unusual case, a worry or something a later step must know. This note stays in the "
    'conversation for later steps. Write "nothing" if there is nothing to add.'
)


@cache
def _with_why(tool: type[Tool]) -> type[BaseModel]:
    """`tool`'s arguments with a required `why`, the shape its model fills in. A tool of an
    agent that asks why can't have an argument of its own named so."""
    if "why" in tool.model_fields:
        raise TypeError(f"the {tool.name} tool has its own `why`, which the agent's would hide")
    return create_model(tool.__name__, __base__=tool, why=(str, Field(description=WHY)))


@cache
def _with_later_note(arguments: type[BaseModel]) -> type[BaseModel]:
    if "not_asked" in arguments.model_fields:
        raise TypeError(f"{arguments.__name__} already defines the reserved field `not_asked`")
    return create_model(
        arguments.__name__, __base__=arguments, not_asked=(str, Field(description=NOT_ASKED))
    )


@dataclass(frozen=True)
class Agent:
    """What runs on the loop: the agent's name, the purpose that picks its model, what it is
    told to do, the tools it may call, and whether it is given code's system notes (the
    producer is: a pasted page, the shop owner's pause)."""

    name: str
    purpose: str
    instructions: str
    tools: Sequence[type[Tool]]
    reads_system_notes: bool = False
    # The Producer advances the session's read mark as it builds its conversation.
    keeps_read_mark: bool = False
    # Whether each of its tools takes a required `why`, kept on the call's row (spec #247
    # point 7): the producer's do.
    asks_why: bool = False
    asks_for_later_note: bool = False
    # Whether the shop owner's pause holds it: its tools that aren't free answer paused while
    # it does (`Tool.runs_while_paused`). The producer's are.
    pausable: bool = False
    # Whether a model whose paid answer breaks a rule of its output, inside one of its tool
    # calls, is told why and asked again (spec #247 point 8): the producer's are.
    asks_again: bool = False
    # Whether code holds its turn open as it goes to end it, having left it a system note
    # saying why: the producer's holds it while a file sent with a scene's note is unused
    # (agents/note_photos.py). None never holds it.
    holds_the_turn: Callable[[Session], bool] | None = None
    # What code changes in its reply before the owner sees it: the producer's drops a go ask
    # with or right after a first plan (agents/second_go.py), given the turn's tool names.
    # None saves the reply as written.
    edits_the_reply: Callable[[Session, str, Sequence[str]], str] | None = None
    # Additional descriptions for tools this agent shares with another agent.
    tool_guidance: Mapping[str, str] | None = None

    @property
    def turn_enders(self) -> set[str]:
        """The names of its tools that end its turn (`Tool.ends_the_turn`)."""
        return {tool.name for tool in self.tools if tool.ends_the_turn}

    def tool_specs(self) -> list[ToolSpec]:
        specs = [tool.spec(asks_why=self.asks_why) for tool in self.tools]
        if self.asks_for_later_note:
            specs = [replace(spec, arguments=_with_later_note(spec.arguments)) for spec in specs]
        if self.tool_guidance is None:
            return specs
        return [
            replace(spec, description=f"{spec.description}\n\n{guidance}")
            if (guidance := self.tool_guidance.get(spec.name))
            else spec
            for spec in specs
        ]


# What a trace shows for the page panel's message, rather than the whole page pasted.
PASTED_PAGE_IN_TRACE = "[The page panel's pasted page]"


def traced_ad(session: Session, job: Job | None = None) -> tracing.Ad:
    """The ad `session` makes, as its traces are named and tagged: the session's name (with
    the first message it was taken from, while it keeps that name), and
    `job`'s product name and site, the host of its page's final address (or of its product
    link, before the page is read) without "www.". The shared Product supplies those facts
    for a Producer turn that isn't for one ad."""
    # The session takes its name from the first words the user types: photos alone have none.
    said = session.messages.filter(role=Message.Role.USER).exclude(text="")
    first = said.order_by("seq").first()
    named_from = first.text if first and session.name == messages.name_from(first.text) else ""
    product = job.product if job is not None else Product.objects.filter(session=session).first()
    if product is None:
        return tracing.Ad(session.name, first_said=named_from)
    try:
        site = page.site_of(urlsplit((product.page_final_url or product.product_url).strip()))
    except ValueError:
        # A link too broken to read is no site: the ad is named without it. Like every
        # tracing failure it is logged (Sentry takes it as an error), not a notice: a notice
        # would be written again for each message and scene step of the ad (#288, S1).
        logger.exception("Couldn't read the site of Product %s's page for its trace", product.pk)
        site = ""
    return tracing.Ad(session.name, product_card.card_of(product).name, site, first_said=named_from)


@dataclass(frozen=True)
class WorkEnd:
    read_up_to: int
    withdrawn_wake: bool = False


def run(
    agent: Agent,
    session: Session,
    *,
    woken_by: Sequence[str] = (),
    before_turn: Callable[[Session], ToolCall | None] | None = None,
    before_reply: Callable[[], None] | None = None,
) -> WorkEnd:
    """Let `agent` work until it replies, or report that its only wake was withdrawn.
    `woken_by` names the scene steps whose finishing started it, for its trace.
    `before_turn` can start a page read before the model is asked. `before_reply` can
    deliver work when the agent's tools are done."""
    message = session.messages.filter(role=Message.Role.USER).last()
    with tracing.message_work(
        agent.name,
        session_id=str(session.pk),
        ad=traced_ad(session),
        # A whole pasted page is the page now, not something said: its trace names it.
        message=(PASTED_PAGE_IN_TRACE if message.pasted_page else message.text) if message else "",
        trace_id=message.trace_id if message else "",
        woken_by=woken_by,
    ) as traced:
        # Each later time it works on the message adds to the trace started now.
        if message is not None and not message.trace_id:
            message.trace_id = traced.ids()[0]
            message.save(update_fields=["trace_id"])
        before = session.messages.order_by("seq").values_list("seq", flat=True).last() or 0
        end = _work(agent, session, before_turn=before_turn, before_reply=before_reply)
        if traced.recording():
            # The work may have read the page or planned the ad: its names are known now.
            session.refresh_from_db(fields=["name"])
            traced.name_after(traced_ad(session), session_id=str(session.pk))
            said = session.messages.filter(role=Message.Role.AGENT, seq__gt=before)
            tracing.said(traced, [text for text in said.values_list("text", flat=True) if text])
        return end


def _work(
    agent: Agent,
    session: Session,
    *,
    before_turn: Callable[[Session], ToolCall | None] | None = None,
    before_reply: Callable[[], None] | None = None,
) -> WorkEnd:
    """Let `agent` work, and, for the Producer, record when it stops: a message sent from
    then on arrived while it was idle, not while a turn was in flight."""
    if agent.name == "producer":
        # Work may have ended while it was idle (a page video watched, a step dropped).
        back_to_bedrock_when_done(session)
        back_to_azure_when_done(session)
    try:
        return _turns(agent, session, before_turn=before_turn, before_reply=before_reply)
    finally:
        if agent.name == "producer":
            # However the work ended, a card it was writing is either saved or not coming.
            card_words.clear(session.pk)
            back_to_bedrock_when_done(session)
            back_to_azure_when_done(session)
        if agent.keeps_read_mark:
            # Only once it has gathered since it last went idle: a run that failed before its
            # first turn leaves the last idle time standing.
            _in_a_turn(Session.objects.filter(pk=session.pk)).update(
                producer_idle_since=timezone.now()
            )


def back_to_bedrock_when_done(session: Session) -> None:
    """A chat moved to the direct API or to a later Bedrock door when Bedrock's first door
    was too busy tries that first door again once its work is done: no scene step running
    and no page video being watched, as its Producer stops or starts. Until then it stays
    where it moved, so the ads it is making keep one route and cache."""
    moved = (
        _chat_when_done(session)
        .filter(Q(claude_on_direct=True) | ~Q(claude_bedrock_door=""))
        .update(claude_on_direct=False, claude_bedrock_door="")
    )
    if moved:
        logger.info(
            "Claude route for chat %s: back to Bedrock's first door (its work is done)",
            session.pk,
        )


def back_to_azure_when_done(session: Session) -> None:
    """After an outage move, let the next GPT turn try Azure when the current work is done."""
    moved = (
        _chat_when_done(session)
        .filter(openai_producer_route=Session.OpenAIProducerRoute.AZURE_DOWN)
        .update(openai_producer_route="")
    )
    if moved:
        logger.info("GPT Producer route for chat %s: back to Azure (its work is done)", session.pk)


def _chat_when_done(session: Session) -> QuerySet[Session]:
    return (
        Session.objects.filter(pk=session.pk)
        .exclude(Exists(running_steps(OuterRef("pk"))))
        .exclude(Exists(watching_page_videos(OuterRef("pk"), queued=True)))
    )


def _in_a_turn(sessions: QuerySet[Session]) -> QuerySet[Session]:
    """Those of `sessions` whose Producer gathered its conversation since it last went idle:
    a turn of it is in flight, or was when its worker stopped."""
    return sessions.filter(producer_gathered_at__isnull=False).filter(
        Q(producer_idle_since__isnull=True) | Q(producer_idle_since__lt=F("producer_gathered_at"))
    )


def idle_since_its_copy_stopped(sessions: QuerySet[Session]) -> None:
    """For each of `sessions` whose Producer copy stopped mid-turn without going idle, as a
    worker killed mid-turn leaves it: it went idle at its last heartbeat, or as it gathered if
    it never beat after that. A message sent after that came while nothing worked."""
    _in_a_turn(sessions).update(
        producer_idle_since=Greatest(
            F("producer_gathered_at"), Coalesce(F("producer_beat_at"), F("producer_gathered_at"))
        )
    )


def _turns(
    agent: Agent,
    session: Session,
    *,
    before_turn: Callable[[Session], ToolCall | None] | None = None,
    before_reply: Callable[[], None] | None = None,
) -> WorkEnd:
    form_versions = {tool.name: tool.form_version for tool in agent.tools if tool.form_version}
    # A tool that was running when the last worker stopped runs again first: the agent
    # can't take another turn until every tool it asked for has handed back a result.
    interrupted = list(session.tool_calls.filter(agent=agent.name, finished_at__isnull=True))
    for call in interrupted:
        # One of a cut turn that never started is not run; one that started is settled as
        # any other, so work already paid for isn't asked for again.
        if call.started_at is None and cut.is_cut(session.pk, call.turn_stamp):
            _not_run(session, [call])
            continue
        settle(
            agent, call, counted=not call.call_id.startswith(AUTOMATIC_PAGE_CALL), restarted=True
        )
    worked = bool(interrupted)
    while True:
        with transaction.atomic() if agent.keeps_read_mark else nullcontext():
            locked = (
                Session.objects.select_for_update().get(pk=session.pk)
                if agent.keeps_read_mark
                else None
            )
            # While the shop owner's pause holds, the agent takes no turn: it reads what came
            # meanwhile with their next message.
            if agent.pausable and paused(session):
                return WorkEnd(locked.producer_read_up_to if locked is not None else 0)
            stamp = cut.stamp_now(session) if agent.pausable else None
            read_before = locked.producer_read_up_to if locked is not None else 0
            app_call = (
                before_turn(locked) if before_turn is not None and locked is not None else None
            )
            if app_call is None:
                if locked is not None:
                    _decide_which_arrived_mid_work(locked)
                    if agent.name == "producer":
                        from . import picture_fixes

                        picture_fixes.note_waiting(locked)
                    if agent.pausable:
                        _note_the_hold(locked)
                conversation, read_up_to, steps, notes = _conversation(
                    agent, session, freeze_legacy_folds=locked is not None
                )
                if (
                    locked is not None
                    and agent.name == "producer"
                    # Both run: each adds its own note when the conversation lacks it.
                    and _give_page_once(locked, conversation)
                    | _tell_changing_facts(locked, conversation, read_up_to)
                ):
                    conversation, read_up_to, steps, notes = _conversation(
                        agent, session, freeze_legacy_folds=True
                    )
                if (
                    locked is not None
                    and agent.name == "producer"
                    and _give_customer_photos(locked, conversation)
                ):
                    conversation, read_up_to, steps, notes = _conversation(
                        agent, session, freeze_legacy_folds=True
                    )
                gathered_at = timezone.now()
                withdrawn_wake = (
                    locked is not None
                    and not worked
                    and _only_withdrawn(locked, agent, conversation, steps, notes)
                )
                if (
                    locked is not None
                    and agent.name == "producer"
                    and not withdrawn_wake
                    and _end_on_the_apps_side(locked, agent, conversation)
                ):
                    conversation, read_up_to, steps, notes = _conversation(
                        agent, session, freeze_legacy_folds=True
                    )
                # Message writes take the same lock, so the mark and conversation agree.
                if locked is not None:
                    locked.producer_read_up_to = max(read_up_to, locked.producer_read_up_to)
                    locked.producer_gathered_at = gathered_at
                    locked.save(update_fields=["producer_read_up_to", "producer_gathered_at"])
                if withdrawn_wake:
                    return WorkEnd(read_up_to, withdrawn_wake=True)
        if app_call is not None:
            # Code made the call for the messages it read: they come before it.
            if app_call.read_up_to is not None:
                _give(session, app_call.read_up_to, app_call.created_at)
            settle(agent, app_call, counted=False)
            worked = True
            continue
        # Match the saved words before preparing media. A turn from before marked
        # pictures were added may already have answered this same owner message.
        if _nothing_to_answer_since_its_last_turn(agent, session, conversation):
            # A passive page note still belongs in its next Producer turn.
            _read(
                session,
                read_up_to,
                steps,
                [note for note in notes if note.kind not in _PASSIVE_NOTES],
                at=gathered_at,
            )
            if before_reply is not None:
                before_reply()
            return WorkEnd(read_up_to)
        # The read mark is now durable. Extract frames outside the session lock, so the
        # owner can send another message while the worker reads the marked video.
        conversation = _show_marks(session, conversation)
        worked = True
        # The turn is traced with the tools it asked for inside it.
        ads = list(session.jobs.order_by("number")[:2])
        job = ads[0] if len(ads) == 1 else None
        instructions = agent.instructions
        tools = agent.tool_specs()
        # Keep the Producer's instructions and tools stable for Anthropic's prompt cache.
        if agent.purpose != "produce":
            words = presenter_words(job.person_gender if job else "")
            instructions = words.render(instructions)
            tools = [words.tool(spec) for spec in tools]
        # The page shows the first Ideas card's words as the Producer writes them.
        card_saver = card_words.for_turn(session) if agent.name == "producer" else None
        with tracing.agent_turn(agent.name):
            try:
                turn = cut.ask_unless_cut(
                    session,
                    stamp,
                    partial(
                        take_a_turn,
                        session=session,
                        job=job,
                        purpose=agent.purpose,
                        instructions=instructions,
                        conversation=conversation,
                        tools=tools,
                        done="the work on your ad carried on",
                        gathered_at=gathered_at,
                        keep_first_pictures=agent.name == "producer",
                        on_tool_input=card_saver,
                    ),
                )
            except cut.TurnCut:
                _forget_the_read(session, read_before)
                cut.record_cut(
                    session, says=None, calls=None, why="while its model call was still out"
                )
                return WorkEnd(read_before)
            finally:
                if card_saver is not None:
                    card_saver.stop()
            if card_saver is not None and not any(
                call.tool == card_words.CARD_TOOL for call in turn.calls
            ):
                # A turn without a card leaves no words; a refused card's stay until the
                # next one's arrive.
                card_words.clear(session.pk)
            # What the agent said and the tools it asked for are written down together, before
            # any tool runs, so a restart finds both or neither.
            with transaction.atomic():
                # Looked at under the session's lock, which the pause takes too: a turn cut
                # before it is saved leaves nothing in the chat or the agent's conversation.
                if cut.is_cut(session.pk, stamp, lock=True):
                    _forget_the_read(session, read_before)
                    asked = [(each.tool, each.arguments) for each in turn.calls]
                    cut.record_cut(
                        session,
                        says=turn.says or "",
                        calls=[tool for tool, _ in asked],
                        why="as its model answered",
                    )
                    cut.note_not_run(session, asked)
                    return WorkEnd(read_before)
                # Only mark the messages, steps and notes given on this turn.
                _read(session, read_up_to, steps, notes, at=gathered_at)
                if before_reply is not None and not turn.calls:
                    before_reply()
                says = turn.says
                if says and agent.edits_the_reply is not None:
                    says = agent.edits_the_reply(session, says, [call.tool for call in turn.calls])
                if says:
                    reply = messages.add(session, role=Message.Role.AGENT, text=says)
                    # Its own reply is given as it is written, before anything said since.
                    Message.objects.filter(pk=reply.pk).update(producer_given_at=F("created_at"))
                calls = [
                    ToolCall.objects.create(
                        session=session,
                        agent=agent.name,
                        read_up_to=read_up_to,
                        turn_stamp=stamp,
                        tool=asked.tool,
                        form_version=form_versions.get(asked.tool, 0),
                        call_id=asked.call_id,
                        # The turn's reasoning goes with its first call.
                        reasoning_items=list(turn.reasoning_items) if number == 0 else [],
                        **_why_apart(agent, asked.arguments),
                    )
                    for number, asked in enumerate(turn.calls)
                ]
            if not calls:
                if agent.holds_the_turn is not None and agent.holds_the_turn(session):
                    continue
                return WorkEnd(read_up_to)
            for number, call in enumerate(calls):
                # A pause pressed meanwhile cuts the turn between its calls: the one running
                # finishes, and settle answers the rest as not run. A message the owner wrote
                # meanwhile stops the turn there too, for the next model call to read it.
                if agent.pausable and not _is_cut(call) and _owner_wrote_since(session, read_up_to):
                    for unrun in calls[number:]:
                        _answer_unrun(unrun, cut.OWNER_WROTE_NOT_RUN)
                    break
                if not settle(agent, call, new=True):
                    _not_run(session, calls[number:])
                    break


def _is_cut(call: ToolCall) -> bool:
    """Whether `call`'s turn was cut by Pause or Send now: settle answers it as such."""
    with transaction.atomic():
        return cut.call_is_cut(call)


def _owner_wrote_since(session: Session, read_up_to: int) -> bool:
    """Whether the shop owner sent a message the Producer will be given after the turn that
    read up to `read_up_to`. A pasted page is code's to read. One a check also took is still
    given to the Producer, so it counts."""
    return session.messages.filter(
        role=Message.Role.USER, seq__gt=read_up_to, pasted_page=False
    ).exists()


def _decide_which_arrived_mid_work(locked: Session) -> None:
    """Decide, once, for each owner message the Producer is about to gather for the first
    time, whether it arrived while a Producer turn was in flight: after the Producer last
    gathered its conversation and before it went idle after that. One sent while it was idle
    arrived after it went idle, and gets no line (`MID_WORK`)."""
    gathered = locked.producer_gathered_at
    if gathered is None:
        return
    arrived = Q(created_at__gt=gathered)
    idle = locked.producer_idle_since
    if idle is not None and idle >= gathered:
        arrived &= Q(created_at__lt=idle)
    locked.messages.filter(
        arrived, seq__gt=locked.producer_read_up_to, role=Message.Role.USER
    ).update(arrived_mid_work=True)


def _why_apart(agent: Agent, arguments: dict[str, Any]) -> dict[str, Any]:
    """A call's row fields from the arguments it was asked with: for an agent that asks why,
    the `why` apart from the tool's own arguments. The Producer's last box is kept apart
    too. A field that isn't words is empty."""
    fields: dict[str, Any] = {}
    if agent.asks_for_later_note:
        arguments = arguments.copy()
        note = arguments.pop("not_asked", None)
        fields["left_for_later"] = note.strip() if isinstance(note, str) else ""
    if not agent.asks_why:
        return {**fields, "arguments": arguments}
    why = arguments.get("why")
    return {
        **fields,
        "arguments": {key: value for key, value in arguments.items() if key != "why"},
        "why": why.strip() if isinstance(why, str) else "",
    }


@text_step()
def take_a_turn(
    *,
    session: Session,
    job: Job | None,
    purpose: str,
    instructions: str,
    conversation: Sequence[Happened],
    tools: Sequence[ToolSpec],
    done: str,
    gathered_at: datetime,
    since: datetime | None = None,
    keep_first_pictures: bool = False,
    on_tool_input: Callable[[ToolInputSoFar], None] | None = None,
) -> Turn:
    """An agent's turn (`take_turn`), past the safety filter (requirement 22). A model's
    filter refuses a whole turn over one picture in the conversation, so when it refuses, the
    turn is taken again without the pictures it hadn't already looked at in an earlier turn,
    one at a time, newest first, then all together. The agent is told in its tool's result
    which picture is left out and why, every later turn leaves it out too, and it is
    recorded, with a warning line: `done` says what went on without it, as "the work on
    your ad carried on". If the filter still refuses, agents other than the Producer can
    retry without any pictures. Raises the filter's BlockedBySafetyFilter when every try is
    refused."""
    from .producer_summary import before_turn, report_remaining_input, with_summaries

    refused_pictures = _refused_pictures(session, purpose)

    def show(omitted: Sequence[Image]) -> list[Happened]:
        request = _leaving_out(conversation, omitted, by_key=keep_first_pictures)
        return with_summaries(session, request, omitted=omitted) if keep_first_pictures else request

    first_request = _leaving_out(conversation, refused_pictures, by_key=keep_first_pictures)
    recovered: tuple[Turn, list[Image]] | None = None
    summarized = False
    if keep_first_pictures:
        replay = partial(replay_paid_turn, session, conversation=conversation, tools=tools)
        prepared = before_turn(session, first_request, gathered_at, replay)
        recovered = prepared.replayed
        summarized = prepared.summarized
        first_request = prepared.history
        if prepared.made_room:
            # A retry without a refused picture is sent without the thinking too.
            conversation = picture_room.without_thinking(conversation)
    # A picture shown twice is one picture.
    shown = list(
        dict.fromkeys(
            Image(label=picture.label, key=picture.key)
            for each in first_request
            for picture in each.pictures
        )
    )

    @cache
    def looked_at() -> set[str]:
        # Only needed once a turn is refused.
        return {
            picture["key"]
            for images in ModelCall.objects.filter(
                session=session, purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED
            ).values_list("images", flat=True)
            for picture in images
        }

    def ask(kept: list[Image]) -> Turn:
        if keep_first_pictures and cut.this_turn_was_cut():
            raise cut.TurnCut
        request = first_request
        omitted = [image for image in shown if image not in kept]
        if omitted:
            # Format prior refusals and the retry's omissions together, just as they will
            # be formatted from the database once the new refusals are saved.
            request = show([*refused_pictures, *omitted])

        def make_room_for_compaction() -> Sequence[Happened]:
            nonlocal conversation, first_request
            without_refused = _leaving_out(conversation, [*refused_pictures, *omitted], by_key=True)
            rendered = with_summaries(
                session, without_refused, omitted=[*refused_pictures, *omitted]
            )
            if picture_room.make_room(session, without_refused, rendered):
                conversation = picture_room.without_thinking(conversation)
            first_request = show(refused_pictures)
            return show([*refused_pictures, *omitted]) if omitted else first_request

        return take_turn(
            session=session,
            purpose=purpose,
            instructions=instructions,
            conversation=request,
            tools=tools,
            since=since,
            on_reasoning_dropped=(
                partial(_leave_thinking_through, session, request) if purpose == "produce" else None
            ),
            on_tool_input=on_tool_input,
            on_compaction_room=make_room_for_compaction if keep_first_pictures else None,
        )

    try:
        if recovered is None:
            turn, left_out = past_the_safety_filter(
                ask, shown, may_leave_out=lambda image: image.key not in looked_at()
            )
        else:
            turn, left_out = recovered
    except BlockedBySafetyFilter as refused:
        if keep_first_pictures:
            # The Producer's outer retry keeps the conversation it already sent.
            raise
        # A refusal shouldn't end the session over pictures the model looked at before
        # either: one more turn, without every picture, unless that was already tried, or
        # it was the turn the model wrote that was refused, not a picture.
        if refused.of_what_was_made or not any(image.key in looked_at() for image in shown):
            raise
        # The refusal named no picture: it may be the words, so the pictures are left out of
        # this turn only, and the next turn is given them again.
        turn = ask([])
        if not cut.this_turn_was_cut():
            post_notice_or_record(
                session,
                job,
                notices.LEFT_OUT_BY_THE_FILTER,
                f"{left_out_by_the_filter([image.label for image in shown], done)} {GIVEN_AGAIN}",
            )
        return turn
    if left_out:
        with transaction.atomic():
            RefusedPicture.objects.bulk_create(
                RefusedPicture(session=session, purpose=purpose, label=image.label, key=image.key)
                for image in left_out
            )
            if not cut.this_turn_was_cut():
                post_notice_or_record(
                    session,
                    job,
                    notices.LEFT_OUT_BY_THE_FILTER,
                    left_out_by_the_filter([image.label for image in left_out], done),
                )
    if summarized:
        report_remaining_input(session, gathered_at)
    return turn


def replay_paid_turn(
    session: Session, record: ModelCall, conversation: Sequence[Happened], tools: Sequence[ToolSpec]
) -> tuple[Turn, list[Image]] | None:
    """Replay a paid reply and recover any omissions its worker did not get to save."""
    from .producer_summary import with_summaries

    known = _refused_pictures(session, record.purpose)
    producer = record.purpose == "produce"

    def render(omitted: Sequence[Image]) -> list[Happened]:
        request = _leaving_out(conversation, omitted, by_key=producer)
        return with_summaries(session, request, omitted=omitted) if producer else request

    original = render(known)
    shown = {(picture["label"], picture["key"]) for picture in record.images}
    left_out = [
        Image(label=picture.label, key=picture.key)
        for each in original
        for picture in each.pictures
        if (picture.label, picture.key) not in shown
    ]
    replayed = replay_turn(record, render([*known, *left_out]) if left_out else original, tools)
    return (replayed, left_out) if replayed is not None else None


# What the notice of a refusal that named no picture adds: the pictures come back next turn.
GIVEN_AGAIN = "They are given again on the next turn."


def post_notice_or_record(session: Session, job: Job | None, kind: notices.Kind, text: str) -> None:
    """Post a problem notice for `job`, or record it for the session when it has no job yet."""
    if job is not None:
        post_notice(job, kind, text, Message.Level.PROBLEM)
    else:
        notices.record(session, kind, text, Message.Level.PROBLEM)


def without_refused_pictures(
    session: Session, purpose: str, conversation: Sequence[Happened]
) -> list[Happened]:
    """The conversation without the pictures the agent's model refused to look at in an
    earlier turn, each tool's result saying which of its pictures is left out."""
    return _leaving_out(
        conversation, _refused_pictures(session, purpose), by_key=purpose == "produce"
    )


def _refused_pictures(session: Session, purpose: str) -> list[Image]:
    return [
        Image(label=label, key=key)
        for label, key in RefusedPicture.objects.filter(
            session=session, purpose=purpose
        ).values_list("label", "key")
    ]


SHOWN_EARLIER = "(this picture was already shown earlier in the conversation; not sent again)"


def first_pictures(
    conversation: Sequence[Happened], *, seen: set[str] | None = None
) -> list[Happened]:
    """Keep a picture in its first place. Any later occurrence keeps its label."""
    if seen is None:
        seen = set()
    kept: list[Happened] = []
    for each in conversation:
        if each.pictures:
            new: list[Shown] = []
            repeated: list[str] = []
            for picture in each.pictures:
                if picture.key in seen:
                    repeated.append(f"{picture.label} {SHOWN_EARLIER}")
                else:
                    new.append(picture)
                    seen.add(picture.key)
            if repeated:
                each = _pictures_left(each, new, "\n".join(repeated))
        kept.append(each)
    return kept


def _leaving_out(
    conversation: Sequence[Happened], left_out: Sequence[Image], *, by_key: bool = False
) -> list[Happened]:
    """The conversation with the pictures `left_out` taken out of each tool's result, which
    says so in one line. A result with none of them is left as it is."""
    if not left_out:
        return list(conversation)
    gone = {image.key for image in left_out}
    named = {(image.label, image.key) for image in left_out}
    kept: list[Happened] = []
    for each in conversation:
        pictures: list[Shown] = []
        dropped: list[str] = []
        for picture in each.pictures:
            leaving = picture.key in gone if by_key else (picture.label, picture.key) in named
            if leaving:
                dropped.append(picture.label)
            else:
                pictures.append(picture)
        if dropped:
            each = _pictures_left(each, pictures, not_shown(dropped))
        kept.append(each)
    return kept


def _pictures_left(each: Happened, pictures: list[Shown], explanation: str) -> Happened:
    if isinstance(each, ToolUse):
        return each.model_copy(
            update={
                "pictures": pictures,
                "result": with_picture_answer_detail(each.result, explanation),
            }
        )
    assert not isinstance(each, Summary)
    text = (
        with_picture_answer_detail(each.text, explanation)
        if isinstance(each, StepFinished)
        else f"{each.text}\n{explanation}"
    )
    return each.model_copy(update={"pictures": pictures, "text": text})


def not_shown(labels: Sequence[str]) -> str:
    """What an agent is told of the pictures a tool gave that its model's safety filter
    refused to look at, in one line."""
    one = len(labels) == 1
    named = labels[0] if one else f"{', '.join(labels[:-1])} and {labels[-1]}"
    it, isnt = ("it", "isn't") if one else ("them", "aren't")
    return (
        f"{named} {isnt} shown: the AI model's safety filter refused to look at {it}. Carry "
        f"on without {it}."
    )


def _refuse_unrun(call: ToolCall, why: str) -> None:
    """Keep a call the agent asked for before its run was held as refused for `why`, without
    running it, so nothing is paid for once the run has stopped or the shop owner paused."""
    _answer_unrun(call, f"{REFUSED} {why} Nothing was done.")


def _answer_unrun(call: ToolCall, result: str) -> None:
    """Finish a call that never ran with `result`, as a can't."""
    call.result = result
    call.answer = "cant"
    call.finished_at = timezone.now()
    call.save(update_fields=["result", "answer", "finished_at"])


def settle(
    agent: Agent,
    call: ToolCall,
    *,
    counted: bool = True,
    new: bool = False,
    restarted: bool = False,
) -> bool:
    """Run the tool a checkpoint asked for and keep what it handed back, as a ToolAnswer:
    whatever the tool does, refuses or raises, the agent is answered and the run goes on. A
    call not `counted` is code's work, as the fixing agent's is, not an answer to the shop
    owner's message, so a Pause's hold doesn't refuse it. A `new` call, just
    asked for, or one `restarted` after a worker stopped, runs as asked. When either runs
    without the required `why`, its answer reminds the agent and a warning is recorded.
    A `new` call from a turn the shop owner cut is left unrun for the caller to answer.
    In that case settle returns False. Otherwise it returns True."""
    from . import producer_tips

    if new:
        with transaction.atomic():
            was_cut = cut.call_is_cut(call)
        if was_cut:
            return False

    # A tool may commit its answer with its work before the loop finishes the checkpoint.
    # A restart settles that same answer without running the tool or applying a newer pause.
    committed = call.result if restarted and call.answer == "made" else ""
    # One that had started before a worker stopped carries on as running work does: the hold
    # a Pause puts on the work only refuses work not started yet.
    began = restarted and call.started_at is not None
    if restarted and not committed and call.tool in ("show_plan_card", "change_ideas"):
        from .plan_card import saved_card_answer

        committed = saved_card_answer(call)
    boundary_refusal = None if committed else execution_boundary.before_tool(agent, call)
    tool = (
        None if committed else next((tool for tool in agent.tools if tool.name == call.tool), None)
    )
    blocked = None
    ran_without_why = False
    with tracing.tool(call.tool, call.arguments, why=call.why) as traced:
        # Kept before the tool runs, for the scene steps it starts to find. A tool run again
        # after a restart is traced again, and the steps it starts then go inside that run.
        call.trace_id, call.observation_id = traced.ids()
        if not committed and call.started_at is None:
            call.started_at = timezone.now()
        call.save(update_fields=["trace_id", "observation_id", "started_at"])
        if committed:
            answer = ToolAnswer.handed_back(
                ToolResult(committed, [Image(**picture) for picture in call.pictures])
            )
        elif boundary_refusal is not None:
            answer = ToolAnswer.cant(f"{REFUSED} {boundary_refusal} Nothing was done.")
        elif (
            os.environ.get("PLAN_ONLY_TEST") == "1"
            and agent.name == "producer"
            and call.tool in _PLAN_ONLY_STOPPED
        ):
            answer = ToolAnswer.cant(
                f"{REFUSED} This is a plan-only test run: pictures, clips, music and the "
                "words page are off. Write the plan of any ad still without one, then end "
                "your turn. Nothing was done."
            )
        elif _held_by_the_pause(agent, call, tool, exempt=not counted or began):
            answer = ToolAnswer.cant(
                f"{REFUSED} {PAUSED} Nothing was done."
                if paused(call.session)
                else f"{REFUSED} {ON_HOLD_REFUSAL}"
            )
        else:
            try:
                answer = _run(agent, call, tool, restarted=restarted)
            except RequiredStepBlocked as error:
                blocked = error
                answer = ToolAnswer.cant(f"{FAILED} {why_it_failed(error.error, 'the tool')}")
            # Said once it ran, so a tool that starts the ad's job keeps the line with it.
            ran_without_why = (new or restarted) and agent.asks_why and not call.why
            if ran_without_why:
                _say_it_ran_without_a_why(call)
        call.result = answer.text
        call.answer = answer.kind
        # A picture the tool posted, or one already in the chat, says its number (#1424).
        call.pictures = messages.with_chat_picture_numbers(
            call.session,
            [{"label": picture.label, "key": picture.key} for picture in answer.pictures],
        )
        call.finished_at = timezone.now()
        fields = ["result", "answer", "pictures", "asked_about", "finished_at"]
        owns_tip_checkpoint = agent.name == "producer" and call.tool in producer_tips.TIP_TOOLS
        with transaction.atomic() if owns_tip_checkpoint else nullcontext():
            final_guidance = ""
            if owns_tip_checkpoint:
                Session.objects.select_for_update().get(pk=call.session_id)
                checkpoint = (
                    ToolCall.objects.select_for_update().only("finished_at").get(pk=call.pk)
                )
                if checkpoint.finished_at is not None:
                    return True
                if call.answer == "made":
                    final_guidance = producer_tips.append_to(call)
            if call.tip_files:
                fields.append("tip_files")
            if ran_without_why:
                call.result = with_picture_answer_detail(call.result, NO_WHY)
            if final_guidance:
                call.result += f"\n\n{final_guidance}"
            call.save(update_fields=fields)
        tracing.handed_back(traced, call.result, **_level(call.result))
    if blocked is not None:
        # Checkpoint the failure before ending the run, so a later owner message doesn't
        # replay this tool. The other tools this turn asked for must spend nothing too.
        for pending in call.session.tool_calls.filter(agent=agent.name, finished_at__isnull=True):
            _refuse_unrun(pending, "the ad stopped because its required work was blocked.")
        raise blocked
    execution_boundary.after_tool(agent, call)
    return True


NO_WHY = "This call had no `why`: give one sentence saying why you make each call next time."


def _say_it_ran_without_a_why(call: ToolCall) -> None:
    """Record a warning when a call ran with no reason kept for it."""
    text = (
        f"The {call.agent} made its {call.tool} call without saying why, so it ran with "
        "no reason kept for it."
    )
    logger.warning("Session %s: %s", call.session_id, text)
    notices.record(
        call.session, notices.TOOL_WITHOUT_A_WHY, text, Message.Level.PROBLEM, job=call.job
    )


# What is recorded for the developer when a model's paid answer broke a rule of its output
# on every try in a tool call, each after the first told why (spec #247 point 8).
BROKE_A_RULE_AGAIN = (
    "An AI model's answer couldn't be used, even after it was told why and asked again, so "
    "part of making your ad didn't work this time. The producer was told and carries on."
)


def _say_it_broke_a_rule_again(call: ToolCall, broke: AnswerBrokeItsRules) -> None:
    """Record, with a warning line, that `call` failed on a model's answer that broke a rule
    of its output on every try: the rule goes to the server log and to the agent, in the tool's
    answer, not to the shop owner."""
    # The rule it broke goes with the warning, so a developer reading it knows why.
    text = f"{BROKE_A_RULE_AGAIN} The {call.tool} answer broke: {rules_broken(broke)}."
    logger.warning("Session %s: %s", call.session_id, text)
    source = call.job if call.job is not None else notices.product_for(call.session)
    # Recorded once while the last warning in red is this same one: the agent may call again
    # and break the same rule, and a different rule is recorded too.
    warnings = notices.warnings_for_ad(source) if isinstance(source, Job) else source.warnings
    if not warnings or warnings[-1]["text"] != text:
        post_notice(source, notices.ANSWER_BROKE_A_RULE, text, Message.Level.PROBLEM)


def _level(result: str) -> dict[str, str]:
    """How a tool's result is marked in its trace, so a refusal or failure stands out."""
    if result.startswith(FAILED):
        return {"level": "ERROR"}
    if result.startswith(REFUSED):
        return {"level": "WARNING"}
    return {}


# Unfinished checkpoints from older deployments can still name these tools.
_RETIRED_PRODUCER_TOOLS = {"plan_ad", "choose_ad_style", "plan_product_shots", "make_up_a_person"}
_RETIRED_SCENE_TOOLS = {"start_scene_agent", "pass_note"}


def _run(agent: Agent, call: ToolCall, tool: type[Tool] | None, *, restarted: bool) -> ToolAnswer:
    """What the tool answers: what it made, why it refused or failed, or its one question.
    A tool that fails hands the reason back, so the agent can tell the user or try something
    else. A required step's exhausted safety block ends the run instead. A picture no model
    can read fails the tool here, rather than the agent's next turn."""
    try:
        if tool is None:
            if agent.name == "producer" and call.tool == "look":
                raise Refused("call see to show the pictures in your conversation.")
            if agent.purpose == "produce" and call.tool in _RETIRED_PRODUCER_TOOLS:
                raise Refused("That planning tool has been retired. Use write_plan for a new plan.")
            if agent.purpose == "produce" and call.tool in _RETIRED_SCENE_TOOLS:
                raise Refused(
                    "That scene tool has been retired. Use the current scene tools. "
                    "For a change the owner requested, use file_scene_change first."
                )
            raise KeyError(call.tool)
        try:
            given = tool.model_validate(
                call.arguments, context={"restarted": restarted, "form_version": call.form_version}
            )
        except ValidationError as invalid:
            raise Refused(
                f"it was called with arguments it can't use ({_what_is_wrong(invalid)})."
            ) from invalid
        with given.while_working(call):
            with charged_to(call), asking_again(agent.asks_again):
                result = given.run(call)
            if isinstance(result, ToolResult):
                for picture in result.pictures:
                    if not (picture.label and picture.key):
                        raise ValueError(
                            f"the {call.tool} tool gave a picture with no label or key"
                        )
                    check_readable(picture)
        return ToolAnswer.handed_back(result)
    except Refused as refused:
        refused.record_after_rollback()
        return ToolAnswer.cant(f"{REFUSED} {refused} Nothing was done.")
    except Failed as failed:
        return ToolAnswer.cant(f"{FAILED} {failed}")
    except Exception as error:
        if (
            isinstance(error, BlockedBySafetyFilter)
            and tool is not None
            and tool.stops_ad_when_filter_blocks
        ):
            if stopped := _stop_only_its_ad(call, tool, error):
                return ToolAnswer.cant(
                    f"{FAILED} {why_it_failed(error, 'the tool')} "
                    f"Ad {stopped.number} is waiting for the shop owner."
                )
            raise RequiredStepBlocked(call.tool, error) from error
        if not isinstance(error, EXPECTED_FAILURES):
            logger.exception("The %s tool failed for checkpoint %s", call.tool, call.pk)
        # Asked again inside its agent's tool call, the answer broke a rule on every try.
        if agent.asks_again and isinstance(error, AnswerBrokeItsRules):
            _say_it_broke_a_rule_again(call, error)
        else:
            _say_the_tool_failed(call, error)
        return ToolAnswer.cant(f"{FAILED} {why_it_failed(error, 'the tool')}")


def _stop_only_its_ad(call: ToolCall, tool: type[Tool], error: BlockedBySafetyFilter) -> Job | None:
    from .producer_common import AdTool

    job = call.job
    if (
        not issubclass(tool, AdTool)
        or job is None
        or not call.session.jobs.exclude(pk=job.pk).exists()
    ):
        return None
    with transaction.atomic():
        # Publish the chat notice and update the ad under the same lock order as a card answer.
        Session.objects.select_for_update().get(pk=call.session_id)
        notices.post_notice(
            job,
            notices.AD_WAITING_AFTER_FILTER,
            f"The AI service's safety filter stopped work on ad {job.number}. "
            f"Send me a message to pick up ad {job.number}.",
            Message.Level.PROBLEM,
        )
        notices.post_notice(
            job,
            notices.REQUIRED_AD_STEP_BLOCKED,
            f"The safety filter blocked required step {call.tool} for ad {job.number} ({error}).",
            Message.Level.PROBLEM,
        )
    return job


def _scene_of(call: ToolCall) -> int | None:
    """The scene `call` worked on: a scene agent's own, or the one the tool was called for."""
    if call.agent_fix is not None:
        return call.agent_fix.step.scene.number
    scene = call.arguments.get("scene") if isinstance(call.arguments, dict) else None
    return scene if isinstance(scene, int) and not isinstance(scene, bool) else None


def _say_the_tool_failed(call: ToolCall, error: Exception) -> None:
    """Record for the developer that `call`'s tool raised, naming the agent, the tool, the
    scene and the error, so the warnings report lists it: the agent is only told why."""
    scene = _scene_of(call)
    on = f" on scene {scene}" if scene is not None else ""
    # An unexpected error's own words can hold anything (a path, a secret): they stay in the
    # server log, and the report names only what was raised.
    said = f": {error}" if isinstance(error, EXPECTED_FAILURES) else ", details in the server log"
    text = (
        f"The {call.agent}'s {call.tool} tool failed{on} ({type(error).__name__}{said}). "
        "The agent was told and carries on."
    )
    notices.record(
        call.session, notices.TOOL_FAILED, text, Message.Level.PROBLEM, scene=scene, job=call.job
    )


def why_it_failed(error: Exception, stopped: str) -> str:
    """Why work failed, for the agent, from what it raised. `stopped` names the work, such
    as "the tool", for an error nobody expected, whose details are only in the server log."""
    if isinstance(error, UnusableReply):
        return f"a model's answer couldn't be used ({error})."
    if isinstance(error, OutsideServiceDown):
        return f"an outside service stayed down after several tries ({error})."
    if isinstance(error, UnreadableImage):
        return f"{error}. Only {IMAGE_TYPE_NAMES} pictures can be shown to a model."
    if isinstance(error, BlockedBySafetyFilter) and error.of_what_was_made:
        return (
            f"the AI service's safety filter refused what the model made, every time it was "
            f"made ({error}). Change what is asked, or go on without it."
        )
    if isinstance(error, BlockedBySafetyFilter):
        return (
            f"the AI service's safety filter refused what it was sent ({error}). The same "
            "request is refused again, so change what is asked, or go on without it."
        )
    if isinstance(error, ClipFailed):
        return f"the video model couldn't make the clip ({error})."
    if isinstance(error, ReferencePhotoUnusable):
        return f"{error}"
    if isinstance(error, NotSetUp):
        return f"the app isn't set up for it ({error}). Trying again won't help."
    if isinstance(error, RefusedForMoney) and error.service:
        return (
            f"our {error.service} account is out of money, so nothing that needs "
            f"{error.service} can be made until it is topped up ({error}). Trying again won't "
            "help."
        )
    if isinstance(error, RefusedForMoney):
        return f"{OUT_OF_MONEY} ({error}). Trying again won't help."
    return f"an unexpected error stopped {stopped}. The details are in the server log."


def why_it_failed_plainly(error: Exception) -> str:
    """Why work failed, in plain words for the shop owner, from what it raised."""
    if isinstance(error, UnusableReply):
        return "a model gave an answer we couldn't use."
    if isinstance(error, OutsideServiceDown):
        return "an outside service stayed down."
    if isinstance(error, ClipFailed):
        return "the video model couldn't make it."
    if isinstance(error, UnreadableImage):
        return f"a picture was in a kind models can't read: only {IMAGE_TYPE_NAMES}."
    if isinstance(error, BlockedBySafetyFilter):
        return "the AI service's safety filter blocked it."
    if isinstance(error, ReferencePhotoUnusable):
        return (
            f"your {error.thing} couldn't be drawn from your photo. "
            "I'm carrying on without that photo."
        )
    if isinstance(error, NotSetUp):
        return f"the app isn't set up for it: {error}."
    if isinstance(error, RefusedForMoney) and error.service:
        return "an AI service we use is out of money, so it couldn't be made."
    if isinstance(error, RefusedForMoney):
        return f"{OUT_OF_MONEY}."
    return "something went wrong on our side."


def _what_is_wrong(invalid: ValidationError) -> str:
    """Each argument that can't be used, and why, in one line."""
    wrong = []
    for error in invalid.errors():
        # A tool's own check says why in its own words, without pydantic's "Value error, ".
        why = str(error["ctx"]["error"]) if error["type"] == "value_error" else error["msg"]
        wrong.append(f"{'.'.join(str(part) for part in error['loc'])}: {why}")
    return "; ".join(wrong)


def _only_withdrawn(
    session: Session,
    agent: Agent,
    conversation: list[Happened],
    steps: list[SceneStep],
    notes: list[SystemNote],
) -> bool:
    """A message may have woken this worker and then disappeared before it took a turn."""
    if any(step.producer_read_at is None for step in steps) or any(
        note.read_at is None and note.kind not in _PASSIVE_NOTES for note in notes
    ):
        return False
    pending = session.messages.filter(seq__gt=session.producer_read_up_to)
    if (
        not pending.filter(role=Message.Role.WITHDRAWN).exists()
        or pending.filter(role=Message.Role.USER).exists()
    ):
        return False
    given = last_turn_given(session, agent.purpose)
    conversation = _shown_with_last_summary(session, given, conversation)
    # Passive notes join a later turn but never start one (as in _only_gained_its_answer).
    active = [
        each for each in conversation if not (isinstance(each, StepFinished) and each.passive)
    ]
    given_active = (
        [each for each in given if not (isinstance(each, StepFinished) and each.passive)]
        if given is not None
        else None
    )
    return (
        not active
        or _only_gained_its_answer(agent, given, conversation)
        or given_active is not None
        and len(active) == len(given_active)
        and all(_the_same(now, before) for now, before in zip(active, given_active, strict=True))
    )


def _nothing_to_answer_since_its_last_turn(
    agent: Agent, session: Session, conversation: list[Happened]
) -> bool:
    """Whether all the conversation gained since the agent's last turn is what it said: it
    replied, and nothing has come since for it to answer. An agent started again after its
    worker stopped past its reply has nothing to do."""
    given = last_turn_given(session, agent.purpose)
    conversation = _shown_with_last_summary(session, given, conversation)
    return _only_gained_its_answer(agent, given, conversation)


def _shown_with_last_summary(
    session: Session, given: list[Happened] | None, conversation: list[Happened]
) -> list[Happened]:
    """Compare paid history with the cut in use when that earlier turn was taken."""
    if given and isinstance(given[0], Summary):
        from .producer_summary import with_summaries

        return with_summaries(session, conversation, through=given[0].summary_id)
    return conversation


def _only_gained_its_answer(
    agent: Agent, given: list[Happened] | None, conversation: list[Happened]
) -> bool:
    if given is None:
        return False
    # Passive evidence can join a later turn, but it never starts a turn of its own.
    given = [each for each in given if not (isinstance(each, StepFinished) and each.passive)]
    conversation = [
        each for each in conversation if not (isinstance(each, StepFinished) and each.passive)
    ]
    gained = conversation[len(given) :]
    the_same = len(conversation) >= len(given) and all(
        _the_same(now, then) for now, then in zip(conversation, given, strict=False)
    )
    if not the_same or not gained:
        return False
    if all(
        isinstance(each, Said) and each.by == "agent" and not each.first_reply for each in gained
    ):
        return True
    # A turn whose only calls ended it waits as a reply does. A turn that also called other
    # tools, such as a card shown and its picks taken at once, reads their answers next.
    return all(
        (isinstance(each, Said) and each.by == "agent" and not each.first_reply)
        or (isinstance(each, ToolUse) and each.tool in agent.turn_enders)
        for each in gained
    ) and any(
        isinstance(each, ToolUse)
        and each.tool in agent.turn_enders
        and ToolAnswer.kind_of(each.result) == "made"
        for each in gained
    )


def _the_same(now: Happened, then: Happened) -> bool:
    """Whether `now` and `then` represent the same item from an earlier turn.

    A call keeps its identity when an old checkpoint shows it as a saved fold line.
    """
    if isinstance(now, ToolUse) and isinstance(then, ToolUse):
        return (now.call_id, now.tool) == (then.call_id, then.tool)
    if isinstance(now, Said) and isinstance(then, Said) and now.marked_message is not None:
        if then.marked_message is not None:
            return now.marked_message == then.marked_message
        now = now.model_copy(update={"marked_message": None})
    if isinstance(now, StepFinished) and isinstance(then, StepFinished):
        if now.scene_step_id is not None:
            return now.scene_step_id == then.scene_step_id
        if now.system_note_id is not None:
            return now.system_note_id == then.system_note_id
    # The saved handoff has the rendered items and omits their internal source IDs.
    return now.model_dump() == then.model_dump()


# What the shop owner is told when the producer stopped and a message restarts it (spec #272):
# plain words; why goes to the developer record. Never "start a new chat", except for a chat
# that is full: Julian, Dec 8 2026 (spec #1419), chats are kept going as long as possible, and
# a chat Claude refuses as over its input limit tells the owner to start a new one (CHAT_FULL).
STOPPED = "I had to stop for a moment. Send me any message and I'll pick it up."
CHAT_FULL = (
    "This chat is full, so I can't keep working in it. The ads made here stay here for you to "
    "watch and download. To carry on, start a new chat with your product's link. The new chat "
    "starts fresh and won't know what we said here."
)
FILTER_STOPPED = (
    "The AI service's safety filter wrongly flagged this product, so I can't make this ad. "
    "It isn't your fault. Please try another product."
)


def _leave_thinking_through(session: Session, conversation: Sequence[Happened]) -> None:
    """Claude refused the thinking replayed in `conversation` and the turn was taken
    without it: from now on the chat leaves out the thinking of every call in it and keeps
    the thinking written after it. Each later request keeps its earlier part word for word,
    since the retried turn was already taken with none of that thinking."""
    through = max(
        (
            int(source.removeprefix("tool:"))
            for each in conversation
            if isinstance(each, ToolUse) and (source := each.source_id or "").startswith("tool:")
        ),
        default=0,
    )
    if through:
        Session.objects.filter(pk=session.pk).update(
            producer_thinking_left_through=Greatest("producer_thinking_left_through", through)
        )


def say_it_stopped(
    session: Session, told: str, why: str, *, kind: notices.Kind = notices.PRODUCER_STOPPED
) -> None:
    """Tell the shop owner, as a "needs you" notice, that the producer stopped, as `told`,
    and record `why` for the developer."""
    notices.record(session, notices.PRODUCER_GAVE_UP, why, Message.Level.PROBLEM)
    post_notice(notices.product_for(session), kind, told, Message.Level.PROBLEM)


def _conversation(
    agent: Agent, session: Session, *, freeze_legacy_folds: bool = False
) -> tuple[list[Happened], int, list[SceneStep], list[SystemNote]]:
    """Everything said in the session, every tool the agent called, every scene step its
    tools started that has finished, and, for an agent that reads them, every system note,
    in the order they happened to the agent (`_in_the_order_given`). With it, the number of
    the last message in it, and the scene steps and system notes in it.

    An owner message that arrived while a turn was in flight comes with a line saying its
    last turn didn't see it (`MID_WORK`), decided once as it is first gathered.

    The Producer's first gathering of legacy folds keeps their current rendering for later
    turns. Callers enabling this hold the session lock.

    A message with no words from the agent's side is left out: the app posts one to show
    the shop owner a file, and the tool or step that made the file already tells the agent
    so. Given as the agent's own "[Attached 1 picture]", it was copied as a reply with no
    picture on it. A notice is left out too: it is code telling the shop owner about a
    fallback, which the tool's result already told the agent, and given as the agent's own
    words it would read as something it said. So is the page panel's message: code keeps
    its pasted page as the page, and a system note tells the agent so. A message sent now
    that cut a turn comes with the app's line of that instead (`send_now.line`)."""
    from . import producer_tips, send_now

    said = list(
        session.messages.select_related("answers_plan_card", "marked_video").prefetch_related(
            "attachments", "passages__source"
        )
    )
    finished = (
        _finished_steps(agent, session).select_related("scene__job").order_by("finished_at", "id")
    )
    read = list(finished.filter(producer_read_at__isnull=False))
    unread = list(finished.filter(producer_read_at__isnull=True))
    # A version swapped in from a card waits until code has assembled the ad for it, at the
    # start of the producer's next run, so the producer is never told of a swap before the ad
    # has it.
    # Summary notes join their kept turns in with_summaries, even on the turn doing the cut.
    notes = (
        list(
            session.system_notes.exclude(
                kind=SystemNote.Kind.VERSION_USED, assembled=False
            ).exclude(kind=SystemNote.Kind.SUMMARY_RECOVERY)
        )
        if agent.reads_system_notes
        else []
    )
    calls = list(session.tool_calls.filter(agent=agent.name))
    in_order = _in_the_order_given(
        [
            message
            for message in said
            if message.role != Message.Role.NOTICE
            and not message.pasted_page
            and (message.text or message.role == Message.Role.USER)
        ],
        calls,
        read + unread,
        notes,
    )
    legacy_folds = [call for call in calls if call.fold_line and call.legacy_fold_full is None]
    newest = (
        picture_budget.newest_picture_answers(
            each for each in in_order if isinstance(each, ToolCall)
        )
        if agent.name == "producer" and legacy_folds
        else {}
    )
    still_shown = {each.pk for each in newest.values()}
    has_ad_context = bool(read or unread) or any(
        message.role == Message.Role.USER and message.step_ad is not None for message in said
    )
    second_ad_made = (
        Job.with_dropped.filter(session=session, number=2)
        .values_list("created_at", flat=True)
        .first()
    )
    second_ad_at = second_ad_made if has_ad_context else None
    work = (
        producer_tips.current_step(session)
        if any(producer_tips.has_restorable_advice(each) for each in legacy_folds)
        else None
    )
    for call in legacy_folds:
        call.legacy_fold_full = call.pk in still_shown and not (
            work is not None
            and work.product_shots
            and call.tool in producer_tips.PAGE_TOOLS
            and producer_tips.has_early_scene_advice(call)
        )
        if not call.legacy_fold_full and work is not None:
            call.legacy_fold_advice = work.restore(call)
    if freeze_legacy_folds and agent.name == "producer" and legacy_folds:
        ToolCall.objects.bulk_update(legacy_folds, ["legacy_fold_full", "legacy_fold_advice"])
    # The Producer keeps thinking with each original call across the owner's messages,
    # except the thinking Claude refused once (`_leave_thinking_through`).
    owner_spoke = None
    thinking_after = 0
    if agent.name == "producer":
        thinking_after = (
            Session.objects.filter(pk=session.pk)
            .values_list("producer_thinking_left_through", flat=True)
            .first()
            or 0
        )
    else:
        owner_spoke = max(
            (message.created_at for message in said if message.role == Message.Role.USER),
            default=None,
        )
    conversation: list[Happened] = []
    for each in in_order:
        given_at, _ = _place(each)
        # Once shown, a scene result or owner note keeps the ad context it had on that turn.
        numbered_ads = second_ad_at is not None and (given_at is None or given_at >= second_ad_at)
        # A note's file label names its ad once the chat had a second ad when it was given.
        files_by_ad = second_ad_made is not None and (
            given_at is None or given_at >= second_ad_made
        )
        if (
            numbered_ads
            and isinstance(each, Message)
            and each.role == Message.Role.USER
            and each.step_ad is not None
        ):
            conversation.append(
                StepFinished(
                    text=f"{SYSTEM_NOTE} The following owner message is for ad {each.step_ad}.",
                    source_id=f"message:{each.pk}:ad",
                )
            )
        if isinstance(each, Message) and each.role == Message.Role.USER:
            # A message sent now that cut a turn has its own line, which says it all.
            if each.send_now_cut is not None:
                conversation.append(
                    StepFinished(
                        text=f"{SYSTEM_NOTE} {send_now.line(cast(Any, each.send_now_cut))}",
                        source_id=f"message:{each.pk}:send-now",
                    )
                )
            elif each.arrived_mid_work:
                conversation.append(
                    StepFinished(
                        text=f"{SYSTEM_NOTE} {MID_WORK}", source_id=f"message:{each.pk}:mid-work"
                    )
                )
        conversation.append(
            _as_given(
                each,
                numbered_ads=numbered_ads,
                files_by_ad=files_by_ad,
                reasoning=isinstance(each, ToolCall)
                and each.pk > thinking_after
                and (owner_spoke is None or each.created_at > owner_spoke),
            )
        )
    return conversation, max((message.seq for message in said), default=0), read + unread, notes


type _Given = Message | ToolCall | SceneStep | SystemNote


def _in_the_order_given(
    said: list[Message], calls: list[ToolCall], steps: list[SceneStep], notes: list[SystemNote]
) -> list[_Given]:
    """Everything in the order it happened to the Producer (ticket #1185). What it was given
    keeps the place where it was first given it, and what it made itself (its tool calls,
    its replies) comes where it made it. What it hasn't been given yet comes after all of
    that, so a message, a note or a step's result that came while a turn was in flight sits
    after that turn's reply and the answers of its calls, never before. Items given on the
    same turn come in the order they happened. So each turn's conversation begins with the
    one before, item for item."""
    given: list[tuple[datetime, tuple[datetime, int, int], _Given]] = []
    not_given: list[tuple[tuple[datetime, int, int], _Given]] = []
    everything: list[_Given] = [*said, *calls, *steps, *notes]
    for each in everything:
        at, happened = _place(each)
        if at is None:
            not_given.append((happened, each))
        else:
            given.append((at, happened, each))
    given.sort(key=lambda placed: (placed[0], placed[1]))
    not_given.sort(key=lambda placed: placed[0])
    return [*(each for _, _, each in given), *(each for _, each in not_given)]


def _place(each: _Given) -> tuple[datetime | None, tuple[datetime, int, int]]:
    """When the Producer was first given `each`, or made it (None until it is given), and
    when it happened, then which kind and row it is, so ties never change places."""
    if isinstance(each, Message):
        return each.producer_given_at, (each.created_at, 0, each.pk)
    if isinstance(each, ToolCall):
        return each.created_at, (each.created_at, 1, each.pk)
    if isinstance(each, SceneStep):
        return each.producer_read_at, (each.finished_at or each.started_at, 2, each.pk)
    return each.read_at, (each.created_at, 3, each.pk)


def _show_marks(session: Session, conversation: list[Happened]) -> list[Happened]:
    marks = [
        (index, each, each.marked_message)
        for index, each in enumerate(conversation)
        if isinstance(each, Said) and each.marked_message is not None
    ]
    if not marks:
        return conversation
    videos = {
        video.message.seq: video
        for video in MarkedVideo.objects.filter(
            message__session=session, message__seq__in=[number for _, _, number in marks]
        ).select_related("message__session", "job")
    }
    for index, each, number in marks:
        description, pictures = marked_fix_pictures.for_producer(videos[number])
        conversation[index] = each.model_copy(update={"text": description, "pictures": pictures})
    return conversation


# What a tool that spends answers while the shop owner's pause holds (spec #247 point 14),
# and every call left of a turn asked for before the agent was told of the pause: "starts
# nothing" is the tools' rule, not only the agent's instructions.
PAUSED = (
    "paused. The shop owner pressed pause, so no new work is started until they "
    "write again. Call it again after their message if it is still needed."
)


def paused(session: Session) -> bool:
    """Whether the shop owner's pause holds in `session`, as the database has it now."""
    return Session.objects.filter(pk=session.pk, paused_at__isnull=False).exists()


_PLAN_ONLY_STOPPED = {
    "film", "reuse_clip", "use_shop_photo", "edit_scene_picture", "make_end_picture",
    "make_picture", "draw_product_shots", "draw_scene_picture", "create_music", "assemble_ad",
    "write_words_page", "use_owner_footage", "set_cut_windows", "keep_try", "use_version",
}


def _held_by_the_pause(
    agent: Agent, call: ToolCall, tool: type[Tool] | None, *, exempt: bool = False
) -> bool:
    """Whether the shop owner's pause holds `call`: the agent can be paused, the tool isn't
    one that runs while paused, and the session is paused or its work on hold. A call
    `exempt` from the hold is held by the pause alone: one code made for what the owner sent
    (as reading a link they pasted), which is their own action and not the producer starting
    work, or one that had started before a worker stopped."""
    if not agent.pausable or tool is None or tool.runs_while_paused:
        return False
    if paused(call.session):
        return True
    return not exempt and not tool.runs_on_hold and on_hold(call.session)


# The producer's note of a Pause opens at the Pause's own place in time, says the chat told
# the owner already, and ends saying the hold lasts until the producer resumes
# (agents/pause.py:note, agents/resume_tool.py).
PAUSE_NOTE_OPENS = "The shop owner pressed Pause here."
PAUSE_NOTE_TOLD = "The chat already told the shop owner it paused, so don't say it again."
PAUSE_NOTE_ENDS = "The work is on hold."

# What a tool that starts work answers while the work is on hold (spec #1183): from the shop
# owner's Pause until the producer's resume call succeeds, whatever the owner wrote since.
ON_HOLD_REFUSAL = (
    "the work is on hold since the shop owner's Pause. Their message since then is the "
    "instruction: call resume first with their exact words, then this tool again, unless it "
    "says to wait, stop, talk or decide first, or you can't tell what they want. Nothing was "
    "done."
)

# How the answer of a resume call that ended the hold begins (agents/resume_tool.py).
RESUMED = "The work carries on."

# The line given after the first owner message the producer reads while the work is on hold,
# as the last thing it reads that turn (`_note_the_hold`). The owner pressed Pause and then
# wrote, so their message is the instruction (spec #1374): a change or a question carries the
# work on in the same turn; asking whether to carry on left chats waiting for an hour.
ON_HOLD_LINE = (
    "The work is still on hold since the Pause. The shop owner pressed Pause to stop the work "
    "and has now written, so the message above is their instruction. If it asks for a change, "
    "corrects something or picks one of the options you offered, and you are sure what they "
    "want, make the change, call resume, then call the tools still needed in this same turn, "
    "and tell them in a line or two what changed and what is being made; don't ask them for a "
    "go first. If it only asks or says something that changes nothing, answer it, call resume "
    "and carry on in this same turn. If it says to wait, stop or hold on, or that they want "
    "to talk or decide first, answer and start nothing, and say plainly the work stays "
    "stopped until they say to carry on; a correction that opens with a word such as "
    '"wait" is still a correction. Only if you can\'t tell what they want, ask one short '
    "question and start nothing that depends on the answer."
)


def on_hold(session: Session) -> bool:
    """Whether the work in `session` is on hold, as the database has it now: from the shop
    owner's Pause until the producer's resume call succeeds."""
    return Session.objects.filter(pk=session.pk, on_hold_since__isnull=False).exists()


def owner_messages_since(session: Session, at: datetime) -> QuerySet[Message]:
    """The shop owner's messages sent after `at`: written after it, or written before and sent
    with Send now after it."""
    return session.messages.filter(
        Q(created_at__gt=at) | Q(sent_now_at__gt=at), role=Message.Role.USER
    )


def _give_page_once(locked: Session, conversation: list[Happened]) -> bool:
    from .page_for_producer import give_page_once

    return give_page_once(locked, conversation)


def _tell_changing_facts(locked: Session, conversation: list[Happened], read_up_to: int) -> bool:
    from .changing_facts import tell_changes

    return tell_changes(locked, conversation, read_up_to)


def _give_customer_photos(locked: Session, conversation: list[Happened]) -> bool:
    from .page_for_producer import give_customer_photos

    return give_customer_photos(locked, conversation)


# Notes of evidence that join the Producer's next turn but never start one.
_PASSIVE_NOTES = (
    SystemNote.Kind.PAGE_VIDEOS,
    SystemNote.Kind.PAGE_WORDS,
    SystemNote.Kind.CUSTOMER_PHOTOS,
    SystemNote.Kind.CHANGING_FACT,
    SystemNote.Kind.CARRY_ON,
    SystemNote.Kind.PICTURE_FIX,
)


# The note added when the Producer's request would end on its own words (#1473). It tells no
# rule: SYSTEM_NOTE before it says it is the app's.
CARRY_ON = "Carry on from what is above."


def _end_on_the_apps_side(locked: Session, agent: Agent, conversation: list[Happened]) -> bool:
    """When the turn about to be taken would send Claude a request that ends with the
    Producer's own side, add a note at the end, saved, so it keeps its place on every later
    request (ADR 0026). Claude refuses a request whose last message is not the user's. It
    ends there when the app posts lines as the Producer's own and starts it, as the Ideas
    card's "Ad N: I'll make…" lines (plan_card._acknowledge), or when a summary's kept part
    ends on that side. A Producer started again after its own reply with nothing new takes no
    turn, so it gets no note. Says whether a note was added."""
    from gateway.anthropic_adapter import ends_with_the_user
    from gateway.gateway import producer_model

    from .producer_summary import with_summaries

    if not producer_model(locked).startswith("claude-"):
        return False
    if ends_with_the_user(with_summaries(locked, conversation)):
        return False
    if _nothing_to_answer_since_its_last_turn(agent, locked, conversation):
        return False
    SystemNote.objects.create(session=locked, kind=SystemNote.Kind.CARRY_ON, text=CARRY_ON)
    return True


def _note_the_hold(locked: Session) -> None:
    """While the work is on hold, give the on-hold line after the owner messages the producer
    is about to read for the first time, as the last thing it reads: a note not given yet,
    dated now so it comes after them. One line per turn that reads such a message; once given,
    it keeps its place."""
    if locked.on_hold_since is None:
        return
    if (
        not owner_messages_since(locked, locked.on_hold_since)
        .filter(seq__gt=locked.producer_read_up_to)
        .exists()
    ):
        return
    waiting = locked.system_notes.filter(kind=SystemNote.Kind.ON_HOLD, read_at__isnull=True)
    if not waiting.update(created_at=timezone.now()):
        SystemNote.objects.create(session=locked, kind=SystemNote.Kind.ON_HOLD, text=ON_HOLD_LINE)


def _not_run(session: Session, calls: Sequence[ToolCall]) -> None:
    """Answer each call of a cut turn as not run, starting nothing, and add them to what the
    agent reads next of the cut: the pause's note, or the line of the message sent now."""
    not_run = cut.not_run(session.pk)
    for call in calls:
        _answer_unrun(call, not_run)
    cut.note_not_run(session, [(call.tool, call.arguments) for call in calls])


def _forget_the_read(session: Session, read_before: int) -> None:
    """Put the read mark back where it was before a cut turn: the messages that turn was
    given were never answered, so they are waiting again."""
    Session.objects.filter(pk=session.pk, producer_read_up_to__gt=read_before).update(
        producer_read_up_to=read_before
    )


def unread_pause_notes(session: Session) -> QuerySet[SystemNote]:
    """The notes of the shop owner's pause the producer hasn't been given yet."""
    return session.system_notes.filter(kind=SystemNote.Kind.PAUSED, read_at__isnull=True)


def unread_swap_notes(session: Session) -> QuerySet[SystemNote]:
    """The notes of versions the shop owner swapped in from scenes' cards that the producer
    hasn't been given yet."""
    return session.system_notes.filter(kind=SystemNote.Kind.VERSION_USED, read_at__isnull=True)


def unread_steps(agent: Agent, session: Session) -> QuerySet[SceneStep]:
    """The scene steps `agent` started in the session that have finished, and that it
    hasn't been given yet."""
    return _finished_steps(agent, session).filter(producer_read_at__isnull=True)


def _finished_steps(agent: Agent, session: Session) -> QuerySet[SceneStep]:
    """The scene steps the agent started in the session that have ended. A pause note
    covers work cancelled before a worker took it. Inline crops come back as the tool's
    own answer. The Producer keeps any result it read before the owner dropped an ad."""
    unread_at_drop = (
        Q(producer_read_at__isnull=True) | Q(producer_read_at__gte=F("scene__job__dropped_at"))
        if agent.name == "producer"
        else Q()
    )
    return (
        SceneStep.objects.filter(
            tool_call__session=session,
            tool_call__agent__in=step_agents(agent.name),
            finished_at__isnull=False,
        )
        .exclude(status=SceneStep.Status.CANCELLED, result="")
        .exclude(Q(scene__job__dropped_at__isnull=False) & unread_at_drop)
        .exclude(
            kind__in=[SceneStep.Kind.CLIP, SceneStep.Kind.TRANSCRIPT],
            tool_call__scene_steps__kind=SceneStep.Kind.FILM_SCENE,
        )
        .exclude(kind=SceneStep.Kind.DRAW_SCENE_PICTURE, result="")
        .exclude(tool_call__tool__in=("reuse_clip", "use_owner_footage"))
    )


def _read(
    session: Session,
    read_up_to: int,
    steps: list[SceneStep],
    notes: list[SystemNote],
    *,
    at: datetime,
) -> None:
    """Keep when these messages, scene results and system notes were gathered for the turn.

    Mark them together so they retain their order and the ad context the turn had.
    """
    _give(session, read_up_to, at)
    mark_given(SceneStep.objects.filter(pk__in=[step.pk for step in steps]), at)
    SystemNote.objects.filter(pk__in=[note.pk for note in notes], read_at__isnull=True).update(
        read_at=at
    )


def mark_given(steps: QuerySet[SceneStep], at: datetime) -> None:
    """Mark the `steps` not given to the producer yet as given `at`. Each keeps the scene
    number it was given with (_as_given), whatever a later plan edit renumbers."""
    steps.filter(producer_read_at__isnull=True).update(
        producer_read_at=at,
        given_as_scene=Subquery(
            Scene.with_removed.filter(pk=OuterRef("scene_id")).values("number")
        ),
    )


def _give(session: Session, read_up_to: int, at: datetime) -> None:
    """Mark the messages up to `read_up_to` not given to the producer yet as given `at`."""
    session.messages.filter(seq__lte=read_up_to, producer_given_at__isnull=True).update(
        producer_given_at=at
    )


# How a system note begins, so the agent reads it as the app's and not the shop owner's.
SYSTEM_NOTE = "From the app, not the shop owner:"

# The line given directly before an owner message that arrived while the Producer was
# working (ticket #1185): its last turn never saw the message.
MID_WORK = (
    "The shop owner sent the next message while you were working. Your last turn did not "
    "see it. Answer it, apply it to work that has not started, say in one line what it "
    "means for work already being made, and carry on with what is still wanted."
)


def _as_given(
    happened: Message | ToolCall | SceneStep | SystemNote,
    *,
    numbered_ads: bool = False,
    files_by_ad: bool = False,
    reasoning: bool = False,
) -> Happened:
    if isinstance(happened, SceneStep):
        # The scene's number when the result was given, not after a later renumbering.
        scene = happened.given_as_scene or happened.scene.number
        prefix = f"Ad {happened.scene.job.number}, scene {scene}: " if numbered_ads else ""
        text = prefix + producer_history.step_answer(happened.result)
        if happened.pictures_hidden:
            hint = picture_budget.step_recovery_hint(happened.pk)
            text = with_picture_answer_detail(text, f"Its pictures are no longer shown. {hint}")
        return StepFinished(
            text=text,
            source_id=f"step:{happened.pk}",
            pictures=[] if happened.pictures_hidden else [Shown(**p) for p in happened.pictures],
            scene_step_id=happened.pk if happened.pictures else None,
        )
    if isinstance(happened, SystemNote):
        text = f"{SYSTEM_NOTE} {producer_history.system_note(happened)}"
        if happened.pictures_hidden:
            note_id = f"{picture_budget.SYSTEM_NOTE_PICTURES}{happened.pk}"
            hint = picture_budget.saved_pictures_hint(note_id)
            text = with_picture_answer_detail(text, f"Its pictures are no longer shown. {hint}")
        return StepFinished(
            text=text,
            source_id=f"note:{happened.pk}",
            passive=happened.kind in (*_PASSIVE_NOTES, SystemNote.Kind.SUMMARY_RECOVERY),
            pictures=[] if happened.pictures_hidden else [Shown(**p) for p in happened.pictures],
            system_note_id=happened.pk if happened.pictures else None,
        )
    if isinstance(happened, ToolCall) and happened.fold_line and not happened.legacy_fold_full:
        # As one line: its tool, scene, outcome and the call's why, as it was made.
        result = fold.as_folded(happened)
        if happened.legacy_fold_advice:
            result += "\n\n" + happened.legacy_fold_advice
        return ToolUse(
            call_id=happened.call_id,
            source_id=f"tool:{happened.pk}",
            tool=happened.tool,
            arguments={"why": happened.why} if happened.why else {},
            result=picture_budget.saved_answer(happened.tool, result),
        )
    if isinstance(happened, ToolCall):
        arguments = happened.arguments
        if happened.tool in ("remake_person", "use_version") and "cost_quote" in arguments:
            arguments = arguments.copy()
            old_approval = arguments.pop("cost_quote")
            arguments.setdefault("approval", old_approval)
        result = producer_history.tool_answer(
            happened.tool, picture_budget.saved_answer(happened.tool, happened.result)
        )
        if happened.pictures_hidden:
            hint = picture_budget.saved_pictures_hint(happened.call_id)
            result = with_picture_answer_detail(result, f"Its pictures are no longer shown. {hint}")
        # Replay both fields, which were saved apart from the tool's own arguments.
        if happened.why:
            arguments = {**arguments, "why": happened.why}
        if happened.left_for_later:
            arguments = {**arguments, "not_asked": happened.left_for_later}
        return ToolUse(
            call_id=happened.call_id,
            source_id=f"tool:{happened.pk}",
            tool=happened.tool,
            arguments=arguments,
            result=result,
            pictures=[] if happened.pictures_hidden else [Shown(**p) for p in happened.pictures],
            reasoning=happened.reasoning_items if reasoning else [],
        )
    text = messages.as_read(happened, numbered=True, numbered_ads=files_by_ad)
    if happened.role == Message.Role.AGENT:
        text = producer_history.agent_reply(text)
    if happened.role == Message.Role.USER and happened.answers_plan_card is not None:
        # Imported here: the plan card's tool is built on this module.
        from .plan_card import for_producer

        text = f"{text}\n\n{for_producer(happened.answers_plan_card)}"
    return Said(
        by="user" if happened.role == Message.Role.USER else "agent",
        source_id=f"message:{happened.pk}",
        text=text,
        first_reply=happened.first_reply,
        marked_message=happened.seq if hasattr(happened, "marked_video") else None,
    )
