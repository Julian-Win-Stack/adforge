"""Summarize the old part of a quiet or oversized Producer conversation."""

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from chat import messages
from chat.models import Message, Session
from gateway.anthropic_adapter import summary_cut
from gateway.gateway import compact_producer, producer_model, summarize_producer
from gateway.models import ModelCall
from gateway.types import (
    OPENAI_COMPACTION,
    Happened,
    Image,
    ModelRequestFailed,
    Said,
    Shown,
    Summary,
    ToolUse,
    Turn,
    TurnHandoff,
    compaction_picture_count,
)
from jobs import job_locks, notices
from jobs.models import Product, SceneStep

from .models import ProducerSummary, SystemNote

logger = logging.getLogger(__name__)
_AFTER_DELIVERY_KEEP = 3
_SAFETY_KEEP = 12
RECOVERY_WITH_PHOTOS = "The photos in use follow."
RECOVERY_WITHOUT_PHOTOS = "No shop or owner photos need to be shown again."
SUMMARIZING_LINE = (
    "This chat has gotten long, so I'm tidying up my notes first. "
    "This reply will take a little longer than usual, just this once."
)


@dataclass(frozen=True)
class PreparedTurn:
    history: list[Happened]
    replayed: tuple[Turn, list[Image]] | None = None
    summarized: bool = False
    # Old pictures left the conversation for room, and the thinking given back with them.
    made_room: bool = False


SUMMARY_INSTRUCTIONS = """\
Summarize the earlier work between the shop owner, the app and the Producer that makes
video ads. The recent turns follow this summary word for word. Answer with the summary
text only. Do not call tools.

Keep the following, in order:
1. Every request, rule and preference from the shop owner, quoted word for word, with
   the message and point in the ad work when it was given. Include small requests too.
2. The ads requested, the ideas chosen for each, and their titles, story, people, length,
   options and prices to show.
3. The decisions and their reasons for plans, scenes, selected pictures and clips, music,
   on-screen words and end cards.
4. What failed, why, and what was done about it.
5. The names and numbers later work refers to, including library photos, starting pictures,
   scene and clip tries, ad versions and files.
6. What is finished, what the shop owner saw, and what remains open or was offered.
"""


def _last_turn(session_id: str) -> ModelCall | None:
    return (
        ModelCall.objects.filter(
            session_id=session_id, purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED
        )
        .order_by("created_at", "pk")
        .last()
    )


def before_turn(
    session: Session,
    history: Sequence[Happened],
    gathered_at: datetime,
    replay: Callable[[ModelCall], tuple[Turn, list[Image]] | None],
) -> PreparedTurn:
    """Shorten an oversized Producer request once, or recover a turn already paid for."""
    from . import loop, picture_room

    rendered = with_summaries(session, history)
    if made_room := picture_room.make_room(session, history, rendered):
        history = picture_room.without_thinking(history)
        rendered = with_summaries(session, history)
    last = _last_turn(str(session.pk))
    input_tokens = (last.input_tokens or 0) if last is not None else 0
    max_pictures = settings.PRODUCER_SUMMARY_SAFETY_PICTURES
    if _picture_count(rendered) <= max_pictures and (
        last is None
        or input_tokens < settings.PRODUCER_SUMMARY_SAFETY_INPUT_TOKENS
        or session.producer_summaries.filter(saved_at__gt=last.created_at).exists()
    ):
        # A saved summary already addressed the previous turn's input count.
        return PreparedTurn(rendered, made_room=made_room)
    if last is not None and (paid := replay(last)) is not None:
        # A worker may have paid for this same turn before it stopped. Reuse the answer
        # before changing its conversation and having to pay for it again.
        return PreparedTurn(rendered, replayed=paid, made_room=made_room)
    claude = producer_model(session).startswith("claude-")
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        if (
            locked.deleted_at is not None
            or locked.paused_at is not None
            or locked.producer_gathered_at != gathered_at
            or loop.owner_messages_since(locked, gathered_at).exists()
        ):
            return PreparedTurn(rendered, made_room=made_room)
        fields = {"input_tokens_before": input_tokens, "worker_copy": locked.producer_copy}
        attempt, claimed = ProducerSummary.objects.get_or_create(
            session=session,
            after_turn=last,
            reason=ProducerSummary.Reason.SAFETY_LINE,
            defaults=fields,
        )
        producer_copy, stamp = locked.producer_copy, locked.cut_stamp
        abandoned = (
            not claimed
            and attempt.outcome == ProducerSummary.Outcome.PENDING
            and attempt.worker_copy != producer_copy
            and _finish(attempt, ProducerSummary.Outcome.FAILED)
        )
        if not claimed:
            claimed = _try_again(attempt, gathered_at, fields)
        if claimed and not claude:
            tell_owner_if_summarizing(locked)
    if abandoned:
        notices.record(
            session,
            _failure_kind(session),
            f"Producer safety summary {attempt.pk} was left unfinished by the previous worker.",
            Message.Level.PROBLEM,
        )
    if not claimed:
        return PreparedTurn(rendered, made_room=made_room)

    def may_save(locked: Session) -> bool:
        # The summary replaces only the old part of an append-only conversation, so a message
        # the owner sent meanwhile, plain or with Send now, leaves it right: keep it, and the
        # message is answered after it. Without it the next request stays over the limit.
        return (
            locked.producer_copy == producer_copy
            and locked.producer_gathered_at == gathered_at
            and locked.paused_at is None
            and (locked.cut_stamp == stamp or locked.cut_by == Session.CutBy.SEND_NOW)
        )

    summarized = make_summary(attempt, rendered, _SAFETY_KEEP, may_save)
    if summarized:
        rendered = with_summaries(session, history)
        if not claude and picture_room.make_room(session, history, rendered):
            made_room = True
            history = picture_room.without_thinking(history)
            rendered = with_summaries(session, history)
        remaining = _picture_count(rendered)
        if remaining > max_pictures:
            notices.record(
                session,
                _failure_kind(session),
                f"The Producer's request still has {remaining} pictures after its safety summary. "
                f"Its safety line is {max_pictures}.",
                Message.Level.PROBLEM,
            )
    elif attempt.outcome == ProducerSummary.Outcome.NO_CUT:
        notices.record(
            session,
            _failure_kind(session),
            "The Producer did not have enough complete messages for a safety summary.",
            Message.Level.PROBLEM,
        )
    return PreparedTurn(rendered, summarized=summarized, made_room=made_room)


def _try_again(attempt: ProducerSummary, gathered_at: datetime, fields: dict[str, Any]) -> bool:
    """Claim again a safety summary that failed or was discarded before this turn started:
    without it the next request stays over the model's limit and the chat can never go on.
    Claiming stamps the attempt with this turn, so one turn start asks for it once."""
    claimed = ProducerSummary.objects.filter(
        pk=attempt.pk,
        outcome__in=(ProducerSummary.Outcome.FAILED, ProducerSummary.Outcome.DISCARDED),
        created_at__lt=gathered_at,
    ).update(
        outcome=ProducerSummary.Outcome.PENDING,
        model_call=None,
        created_at=timezone.now(),
        **fields,
    )
    if claimed:
        attempt.refresh_from_db()
    return bool(claimed)


def tell_owner_if_summarizing(session: Session) -> None:
    """Tell the owner, once per safety summary, that the reply to the message they just
    sent waits on it. Called under the session's lock as their message is kept."""
    attempt = (
        session.producer_summaries.filter(
            reason=ProducerSummary.Reason.SAFETY_LINE, outcome=ProducerSummary.Outcome.PENDING
        )
        .order_by("-created_at")
        .first()
    )
    if attempt is None:
        return
    told = any(
        warning.get("kind") == notices.SUMMARIZING_LONG_CHAT.name
        and datetime.fromisoformat(warning["at"]) >= attempt.created_at
        for warning in notices.warnings_for(session)
    )
    if not told:
        notices.record(session, notices.SUMMARIZING_LONG_CHAT, SUMMARIZING_LINE, Message.Level.INFO)


def report_remaining_input(session: Session, gathered_at: datetime) -> None:
    """Record when the turn after a safety summary still used too many input tokens."""
    call = _last_turn(str(session.pk))
    line = settings.PRODUCER_SUMMARY_SAFETY_INPUT_TOKENS
    if call is not None and call.created_at >= gathered_at and (call.input_tokens or 0) >= line:
        notices.record(
            session,
            _failure_kind(session),
            f"The Producer still used {call.input_tokens} input tokens after its safety summary. "
            f"Its safety line is {line}.",
            Message.Level.PROBLEM,
        )


def schedule_after_delivery(session: Session) -> None:
    """Queue the check when a Producer run has ended, tying it to that run's final turn."""
    last = _last_turn(str(session.pk))
    if last is None:
        return
    try:
        summarize_when_idle.apply_async(
            args=(str(session.pk), last.pk), countdown=settings.PRODUCER_SUMMARY_IDLE_SECONDS
        )
    except Exception:
        logger.exception("Could not schedule a Producer summary for %s", session.pk)
        notices.record(
            session,
            _failure_kind(session),
            "The Producer's after-delivery summary could not be scheduled.",
            Message.Level.PROBLEM,
        )


@shared_task(acks_late=False)
def summarize_when_idle(session_id: str, after_turn: int) -> None:
    """Claim under the session lock, then let the owner write while the model summarizes."""
    from . import loop
    from .producer import PRODUCER

    with transaction.atomic():
        session = Session.objects.select_for_update().filter(pk=session_id).first()
        if session is None or session.deleted_at is not None or session.producer_running:
            return
        last = _last_turn(session_id)
        if (
            last is None
            or last.pk != after_turn
            or (last.input_tokens or 0) < settings.PRODUCER_SUMMARY_MIN_INPUT_TOKENS
            or timezone.now() - last.created_at
            < timedelta(seconds=settings.PRODUCER_SUMMARY_IDLE_SECONDS)
            or loop.owner_messages_since(session, last.created_at).exists()
            or SceneStep.objects.filter(
                tool_call__session=session, finished_at__isnull=True
            ).exists()
            or session.producer_summaries.filter(after_turn=last).exists()
        ):
            return
        attempt = ProducerSummary.objects.create(
            session=session,
            after_turn=last,
            reason=ProducerSummary.Reason.AFTER_DELIVERY,
            input_tokens_before=last.input_tokens or 0,
        )
        history, _, steps, notes = loop._conversation(PRODUCER, session, freeze_legacy_folds=True)
        unread = {f"step:{step.pk}" for step in steps if step.producer_read_at is None} | {
            f"note:{note.pk}" for note in notes if note.read_at is None
        }
        history = [item for item in history if item.source_id not in unread]

    def may_save(locked: Session) -> bool:
        current = _last_turn(session_id)
        return (
            not locked.producer_running
            and current is not None
            and current.pk == after_turn
            and not loop.owner_messages_since(locked, last.created_at).exists()
        )

    try:
        history = loop._show_marks(session, history)
        history = loop.without_refused_pictures(session, PRODUCER.purpose, history)
        rendered = with_summaries(session, history)
    except Exception as error:
        _failed(attempt, error)
        return
    make_summary(attempt, rendered, _AFTER_DELIVERY_KEEP, may_save)


def make_summary(
    attempt: ProducerSummary,
    history: Sequence[Happened],
    kept_assistants: int,
    may_save: Callable[[Session], bool],
) -> bool:
    """Summarize one claimed history. Only a still-current attempt replaces its prefix."""
    from .producer import PRODUCER

    def record_call(call: ModelCall) -> None:
        attempt.model_call = call
        attempt.save(update_fields=["model_call"])
        attempt.refresh_from_db(fields=["outcome"])
        if attempt.outcome != ProducerSummary.Outcome.PENDING:
            ModelCall.objects.filter(pk=call.pk).update(decision=attempt.outcome)

    try:
        claude = producer_model(attempt.session).startswith("claude-")
        allow_opening = attempt.reason == ProducerSummary.Reason.SAFETY_LINE
        cut = (
            summary_cut(history, kept_assistants, allow_opening=allow_opening)
            if claude
            else _gpt_cut(attempt.session, history, kept_assistants, allow_opening)
        )
        if cut is None:
            _finish(attempt, ProducerSummary.Outcome.NO_CUT)
            return False
        first_kept = history[cut].source_id
        last_kept = history[-1].source_id
        assert first_kept and last_kept, "A Producer summary needs durable conversation boundaries."
        cut_source = _source_ref(first_kept)
        end_source = _source_ref(last_kept)
        block = summarize_producer(
            attempt.session,
            instructions=PRODUCER.instructions,
            tools=PRODUCER.tool_specs(),
            conversation=history[:cut],
            summary_instructions=SUMMARY_INSTRUCTIONS,
            on_recorded=record_call,
        )
    except Exception as error:
        _failed(attempt, error)
        return False

    try:
        with transaction.atomic():
            locked = Session.objects.select_for_update().get(pk=attempt.session_id)
            pending = ProducerSummary.objects.select_for_update().filter(
                pk=attempt.pk, outcome=ProducerSummary.Outcome.PENDING
            )
            if not pending.exists():
                return False
            if locked.deleted_at is not None or not may_save(locked):
                _finish(attempt, ProducerSummary.Outcome.DISCARDED)
                return False
            saved_at = timezone.now()
            _add_recovery_note(attempt, history[:cut], history[cut:], saved_at)
            attempt.block = block
            if not claude:
                prefix = TurnHandoff(conversation=list(history[:cut]), tools=[])
                attempt.compaction_input = {
                    "instructions": PRODUCER.instructions,
                    "handoff": prefix.model_dump(mode="json"),
                }
            attempt.cut_source = cut_source
            attempt.end_source = end_source
            attempt.saved_at = saved_at
            return _finish(attempt, ProducerSummary.Outcome.SAVED)
    except Exception as error:
        attempt.refresh_from_db()
        _failed(attempt, error)
        return False


def _failed(attempt: ProducerSummary, error: Exception) -> None:
    if not _finish(attempt, ProducerSummary.Outcome.FAILED):
        return
    logger.warning("Producer summary %s failed", attempt.pk, exc_info=error)
    notices.record(
        attempt.session,
        _failure_kind(attempt.session),
        f"Producer summary {attempt.pk} failed: {error}",
        Message.Level.PROBLEM,
    )


def _finish(attempt: ProducerSummary, outcome: ProducerSummary.Outcome) -> bool:
    updated = ProducerSummary.objects.filter(
        pk=attempt.pk, outcome=ProducerSummary.Outcome.PENDING
    ).update(
        outcome=outcome,
        block=attempt.block,
        compaction_input=attempt.compaction_input,
        cut_source=attempt.cut_source,
        end_source=attempt.end_source,
        saved_at=attempt.saved_at,
        recovery_note_id=attempt.recovery_note_id,
        tip_files=attempt.tip_files,
    )
    if not updated:
        return False
    attempt.outcome = outcome
    if attempt.model_call_id is not None:
        ModelCall.objects.filter(pk=attempt.model_call_id).update(decision=outcome)
    return True


def with_summaries(
    session: Session,
    history: Sequence[Happened],
    *,
    through: int | None = None,
    omitted: Sequence[Image] | None = None,
) -> list[Happened]:
    """Replay each cut after deduping its original tail, then dedupe new items in view.
    Pictures that left for room are gone first, so a picture shown again is shown."""
    from .loop import _as_given, _leaving_out, _refused_pictures, first_pictures
    from .picture_room import apply_left, left_by_place

    left = left_by_place(session)
    history = apply_left(history, left)
    summaries = session.producer_summaries.filter(outcome=ProducerSummary.Outcome.SAVED)
    if through is not None:
        summaries = summaries.filter(pk__lte=through)
    saved = list(summaries.select_related("recovery_note").order_by("saved_at", "pk"))
    if settings.TEST_BOX_ONLY_OPUS_CHATS_ON_ASTRA and not producer_model(session).startswith(
        "claude-"
    ):
        # TEST BOX ONLY: a Claude summary can't be read by GPT; the whole history is kept, so
        # the chat is given uncut and its pictures leave by count as on any GPT chat.
        saved = [
            each
            for each in saved
            if isinstance(each.block, dict) and each.block.get("type") == OPENAI_COMPACTION
        ]
    if not saved:
        return first_pictures(history)

    if omitted is None:
        omitted = _refused_pictures(session, "produce")
    places = {item.source_id: index for index, item in enumerate(history)}
    rendered: list[Happened] = []
    start = 0
    for summary in saved:
        source = _source_id(summary.cut_source)
        end = places.get(_source_id(summary.end_source))
        cut = places.get(source)
        if end is None or cut is None or end < start or summary.block is None:
            notices.record(
                session,
                _failure_kind(session),
                f"Producer summary {summary.pk} has a missing conversation boundary.",
                Message.Level.PROBLEM,
            )
            break
        rendered.extend(first_pictures(history[start : end + 1], seen=_pictures(rendered)))
        # Its kept items already carry the same duplicate labels they had before the cut.
        kept = next(i for i, item in enumerate(rendered) if item.source_id == source)
        rendered = [
            _summary_reference(summary, summary.block),
            *rendered[kept:],
        ]
        if note := summary.recovery_note:
            visible = _leaving_out(apply_left([_as_given(note)], left), omitted, by_key=True)
            rendered.extend(first_pictures(visible, seen=_pictures(rendered)))
        start = end + 1
    rendered.extend(first_pictures(history[start:], seen=_pictures(rendered)))
    return rendered


def _summary_reference(summary: ProducerSummary, block: dict[str, Any]) -> Summary:
    picture_count = 0
    if block.get("type") == OPENAI_COMPACTION:
        picture_count = max(
            compaction_picture_count(block["items"]),
            compaction_picture_count(block.get("alternate", {}).get("items", [])),
        )
        # Model call records need the stable identity of the cut. Only the selected
        # provider sees the actual items, which may contain inline picture data.
        block = {"type": OPENAI_COMPACTION}
    return Summary(
        summary_id=summary.pk,
        block=block,
        source_id=f"summary:{summary.pk}",
        compaction_picture_count=picture_count,
    )


def _picture_count(history: Sequence[Happened]) -> int:
    return sum(
        item.compaction_picture_count if isinstance(item, Summary) else len(item.pictures)
        for item in history
    )


def _failure_kind(session: Session) -> notices.Kind:
    if producer_model(session).startswith("claude-"):
        return notices.CLAUDE_SUMMARY_FAILED
    return notices.GPT_SUMMARY_FAILED


def _gpt_cut(
    session: Session, history: Sequence[Happened], keep: int, allow_opening: bool
) -> int | None:
    # Each ToolUse includes its call, reasoning (on the first call), and result, so
    # its wire items cannot be split. Use paid turns to keep parallel calls together
    # when a response returned no reasoning. Historical calls can lack such a record.
    recorded = session.model_calls.filter(
        purpose="produce",
        outcome=ModelCall.Outcome.SUCCEEDED,
        output__has_key="calls",
    ).values_list("output", flat=True)
    following_calls = {
        call["call_id"] for output in recorded if output for call in output["calls"][1:]
    }
    starts: list[int] = []
    for index, item in enumerate(history):
        if isinstance(item, Said) and item.by == "agent":
            starts.append(index)
        elif isinstance(item, ToolUse) and item.call_id not in following_calls:
            previous = history[index - 1] if index else None
            if not isinstance(previous, Said) or previous.by != "agent":
                starts.append(index)
    if len(starts) > keep or (allow_opening and len(starts) == keep and starts[0] > 0):
        return starts[-keep]
    return None


def compaction_for_service(
    session: Session,
    summary_id: int,
    service: str,
    *,
    rebuild: bool = False,
) -> dict[str, Any]:
    """Get a saved prefix, rebuilding it once on a service that refused the original."""
    from .picture_room import without_missing_compaction_pictures

    summaries = session.producer_summaries.filter(outcome=ProducerSummary.Outcome.SAVED)

    def get() -> tuple[ProducerSummary, dict[str, Any]]:
        summary = summaries.get(pk=summary_id)
        block = summary.block
        if not isinstance(block, dict) or block.get("type") != OPENAI_COMPACTION:
            raise ModelRequestFailed("A Claude summary can only be replayed through Anthropic.")
        return summary, block

    def for_service(block: dict[str, Any]) -> dict[str, Any]:
        alternate: dict[str, Any] | None = block.get("alternate")
        if alternate is not None and alternate["service"] == service:
            return alternate
        return {key: value for key, value in block.items() if key != "alternate"}

    _, saved_block = get()
    block = for_service(saved_block)
    if block["service"] == service or not rebuild:
        return block

    with job_locks.one_at_a_time(job_locks.GPT_COMPACTION_LOCK, str(summary_id)):
        summary, saved_block = get()
        block = for_service(saved_block)
        if block["service"] == service:
            return block
        if summary.compaction_input is None:
            raise ModelRequestFailed("The GPT summary has no saved input to compact again.")
        saved = summary.compaction_input
        handoff = TurnHandoff.model_validate(saved["handoff"])

        def record_call(call: ModelCall) -> None:
            summary.alternate_model_call = call
            summary.save(update_fields=["alternate_model_call"])

        try:
            alternate = compact_producer(
                session,
                instructions=saved["instructions"],
                conversation=without_missing_compaction_pictures(session, handoff.conversation),
                on_recorded=record_call,
                on_openai=service == "openai" and settings.OPENAI_TEXT_ON_AZURE,
            )
        except Exception:
            notices.record(
                session,
                notices.GPT_SUMMARY_FAILED,
                f"Producer summary {summary.pk} could not be rebuilt on {service}.",
                Message.Level.PROBLEM,
            )
            raise
        with transaction.atomic():
            summary.block = {**saved_block, "alternate": alternate}
            summary.save(update_fields=["block"])
            call_id = summary.alternate_model_call_id
            assert call_id is not None, "A rebuilt summary has a recorded model call."
            ModelCall.objects.filter(pk=call_id).update(decision="saved")
        notices.record(
            session,
            notices.GPT_SUMMARY_REBUILT,
            f"Producer summary {summary.pk} was rebuilt after {service} refused its sealed block.",
            Message.Level.PROBLEM,
        )
        return alternate


def _pictures(history: Sequence[Happened]) -> set[str]:
    return {picture.key for item in history for picture in item.pictures}


def _add_recovery_note(
    attempt: ProducerSummary,
    summarized: Sequence[Happened],
    kept: Sequence[Happened],
    saved_at: datetime,
) -> None:
    """Save the photos and pages the Producer needs beside this exact summary cut."""
    from . import playbooks, producer_tips, snapshot

    pictures = _photos_after_summary(attempt.session, summarized, kept)
    tip_files, retained_note_tips, final_guidance = producer_tips.for_summary(attempt.session, kept)
    photos_line = RECOVERY_WITH_PHOTOS if pictures else RECOVERY_WITHOUT_PHOTOS
    text = (
        "The earlier part of the conversation was summarized above. The following turns "
        "are kept word for word. Pictures from the summarized part have left the conversation. "
        "Use read_ad, see, see_page or read_earlier_call to see them again. "
        f"{photos_line}"
    )
    if page := _page_words_after_summary(attempt.session, kept):
        text += f"\n\n{page}"
    if tip_files:
        text += "\n\nAdvice for the current step\n\n" + "\n\n".join(
            playbooks.read(page) for page in tip_files
        )
    read_up_to = Session.objects.values_list("producer_read_up_to", flat=True).get(
        pk=attempt.session_id
    )
    if ads := snapshot.ads_after_summary(
        attempt.session, read_up_to, summarized=_summarized_calls(attempt.session, summarized, kept)
    ):
        text += f"\n\n{ads}"
    if final_guidance:
        text += f"\n\n{final_guidance}"
    attempt.recovery_note = SystemNote.objects.create(
        session=attempt.session,
        kind=SystemNote.Kind.SUMMARY_RECOVERY,
        text=text,
        # Each owner photo says its chat picture number too (#1424).
        pictures=messages.with_chat_picture_numbers(
            attempt.session, [picture.model_dump() for picture in pictures]
        ),
        read_at=saved_at,
    )
    attempt.tip_files = [*tip_files, *retained_note_tips]


def _summarized_calls(
    session: Session, summarized: Sequence[Happened], kept: Sequence[Happened]
) -> set[str]:
    """The Producer's calls this summary takes out of view. An earlier summary's calls count
    too, unless its recovery note, which already carries their notes, stays in the kept turns.
    A note saved before #1425 carries none, so it does not count."""
    from .snapshot import ADS_AFTER_SUMMARY, BREAKDOWN, NOTES_FOR_LATER

    earlier_notes = {
        f"note:{pk}"
        for pk, text in session.producer_summaries.exclude(recovery_note=None).values_list(
            "recovery_note_id", "recovery_note__text"
        )
        if any(mark in text for mark in (ADS_AFTER_SUMMARY, NOTES_FOR_LATER, BREAKDOWN))
    }
    if any(item.source_id in earlier_notes for item in kept):
        return {item.call_id for item in summarized if isinstance(item, ToolUse)}
    in_view = {item.call_id for item in kept if isinstance(item, ToolUse)}
    finished = session.tool_calls.filter(agent="producer", finished_at__isnull=False)
    return set(finished.values_list("call_id", flat=True)) - in_view


def _page_words_after_summary(session: Session, kept: Sequence[Happened]) -> str:
    """The page's words when no turn kept word for word holds them, so the Producer has them
    once in its conversation (#1390)."""
    from .page_for_producer import holds_the_page, page_words

    product = Product.objects.filter(session=session).first()
    if product is None or not product.page_text or holds_the_page(kept):
        return ""
    return "\n".join(page_words(product))


def _photos_after_summary(
    session: Session, summarized: Sequence[Happened], kept: Sequence[Happened]
) -> list[Shown]:
    sheets: dict[int, Shown] = {}
    for item in summarized:
        for picture in item.pictures:
            if (start := _library_sheet_start(picture)) is not None:
                sheets[start] = picture
    kept_sheets = {_library_sheet_start(picture) for item in kept for picture in item.pictures}
    kept_keys = _pictures(kept)
    owner_messages = {
        item.source_id for item in summarized if isinstance(item, Said) and item.by == "user"
    }
    summarized_keys = _pictures(summarized)
    owners = [
        Shown(label=f"Owner photo {number}", key=photo.file)
        for number, photo in messages.owner_photos(session).items()
        if f"message:{photo.message_id}" in owner_messages or photo.file in summarized_keys
    ]
    return [
        *(picture for start, picture in sheets.items() if start not in kept_sheets),
        *(picture for picture in owners if picture.key not in kept_keys),
    ]


def _library_sheet_start(picture: Shown) -> int | None:
    """The starting library number identifies a sheet across changes to its other tiles."""
    if "/sheets/" in picture.key and (
        match := re.match(r"Library pictures? (\d+)\b", picture.label)
    ):
        return int(match[1])
    return None


def _source_ref(source_id: str) -> dict[str, int]:
    """Keep a reference the session copier can relink to its own row."""
    kind, pk = source_id.split(":", 1)
    return {kind: int(pk)}


def _source_id(reference: dict[str, int]) -> str:
    ((kind, pk),) = reference.items()
    return f"{kind}:{pk}"
