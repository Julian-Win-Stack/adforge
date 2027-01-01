import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import NamedTuple
from uuid import UUID, uuid4

from billiard.pool import EX_RECYCLE
from celery import shared_task
from celery.signals import worker_process_shutdown, worker_ready
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from adforge import monitoring, tracing
from adforge.retry import OutsideServiceDown
from chat import messages, owner_waiting, picture_progress
from chat.models import Message, OtherProduct, Session
from gateway.gateway import asking_again, charged_to, checked_before_paid_work
from gateway.models import ModelCall
from gateway.types import (
    BlockedBySafetyFilter,
    ChatTooLong,
    ClipFailed,
    Image,
    RefusedForMoney,
    Shown,
    UnusableReply,
)
from jobs import (
    customer_face,
    notices,
    photo_polish,
    product_card,
    product_look,
    side_check,
    step_lines,
)
from jobs.models import (
    HISTORICAL_SCENE_WORK,
    AgentFix,
    AgentFixTry,
    Job,
    PageCustomerPhotoRun,
    PageVideoWatch,
    ProducedItem,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.notices import post_notice
from jobs.picture_rules import with_picture_answer_detail
from jobs.reference_photos import ReferencePhotoUnusable
from jobs.threads import finish_background_work

from . import (
    asked_changes,
    card_picks,
    dropped_ads,
    live_workers,
    loop,
    one_agent_changes,
    one_agent_filming,
    one_agent_pictures,
    one_agent_scenes,
    other_products,
    own_chats,
    page_customer_photos,
    page_panel,
    page_reads,
    page_video_watch,
    pause,
    producer_page,
    producer_summary,
    queued_steps,
    show_pictures,
    step_signals,
)
from .loop import (
    EXPECTED_FAILURES,
    why_it_failed,
    why_it_failed_plainly,
)
from .models import AUTOMATIC_PAGE_CALL, REPLAN_GO, SystemNote, ToolCall
from .producer import PRODUCER, STEP_NAMES
from .producer_common import _listed, listed_numbers
from .producer_versions import awaits_first_review, publish_first_joins
from .replan_go import awaiting_replan_go
from .scene_agent import shot_side_after_draw, zoom_after_draw
from .scene_agent.draw_starting_picture import DrawRequestInterrupted
from .scene_agent.keep_clip import restore_edits

logger = logging.getLogger(__name__)


# What they are told when the safety filter stopped its turn every time it was taken again.
FILTER_KEPT_STOPPING = loop.FILTER_STOPPED
# What the producer is told as its turn the safety filter stopped is taken the last time: the
# same as the shop owner's "please carry on" did.
FILTER_RETRY_NOTE = (
    "Your last answer was stopped by the AI service's safety filter. Carry on with the ad."
)


# Never handed out again after a crash: Celery can't be relied on to, so a producer that
# died is noticed by its heartbeat stopping, and started again (see wake_producer).
@shared_task(acks_late=False)
def run_producer(session_id: str) -> None:
    """Let the producer work in the session until it replies: every message the shop owner
    sends is its to answer. A turn the safety filter stopped is taken again by itself, and if
    it can't carry on, the chat is told, plainly, and the developer record why."""
    session = Session.objects.get(pk=session_id)
    if session.deleted_at is not None:
        return
    started_at = timezone.now()
    copy = _take_the_session(session)
    if copy is None:
        return
    told = loop.STOPPED
    kind = notices.PRODUCER_STOPPED

    def beat() -> None:
        # Only while it holds the session: once it stopped, or another copy took over from it,
        # a late beat mustn't make the session look worked on.
        now = timezone.now()
        Session.objects.filter(pk=session_id, producer_copy=copy).update(
            producer_seen_at=now, producer_beat_at=now
        )

    beating = _beating(
        settings.PRODUCER_HEARTBEAT_SECONDS, beat, f"The producer in session {session_id}"
    )
    try:
        with (
            beating,
            monitoring.working_on(session=session_id, ad=session.name, step="producer"),
            step_lines.for_producer(copy),
        ):
            _work_until_it_stops(session, copy)
    except loop.RequiredStepBlocked as error:
        why = f"the safety filter blocked required step {error.step} ({error.error})"
        told = FILTER_KEPT_STOPPING
        kind = notices.AD_BLOCKED_BY_FILTER
    except BlockedBySafetyFilter as error:
        why = f"the safety filter stopped its turn every time it was taken ({error})"
        told = FILTER_KEPT_STOPPING
        kind = notices.AD_BLOCKED_BY_FILTER
    except ChatTooLong as error:
        why = (
            f"the chat is over Claude's input limit ({error.tokens:,} tokens, limit "
            f"{error.limit:,}, {error.tokens - error.limit:,} over)"
        )
        told = loop.CHAT_FULL
        kind = notices.CHAT_FULL
    except UnusableReply as error:
        why = f"its AI model's answer couldn't be used ({error})"
    except OutsideServiceDown as error:
        why = f"the AI service stayed down after several tries ({error})"
    except RefusedForMoney as error:
        why = f"our {error.service or 'AI'} account refused for money ({error})"
    except Exception as error:
        logger.exception("The producer stopped in session %s", session_id)
        why = f"an unexpected error happened ({type(error).__name__}: {error})"
    else:
        producer_summary.schedule_after_delivery(session)
        return
    finally:
        tracing.flush()
    # Another product the owner asked for doesn't wait for this chat to work again.
    moved = _opened_despite_the_stop(session)
    # No producer is working any more, so the next message starts one.
    with transaction.atomic():
        publish_first_joins(session, producer_copy=copy, review_interrupted=True)
        why = f"The producer stopped: {why}."
        if moved and kind != notices.AD_BLOCKED_BY_FILTER:
            notices.record(session, notices.PRODUCER_GAVE_UP, why, Message.Level.PROBLEM)
        else:
            full = own_chats.full_chat_product(session) if kind == notices.CHAT_FULL else None
            loop.say_it_stopped(
                session, told, why, kind=kind, other_product=full.pk if full else None
            )
        stopped = Session.objects.filter(pk=session_id, producer_copy=copy).update(
            producer_running=False, **LET_GO
        )
        # A result that arrived while this copy held the session could not wake it.
        if stopped and _review_result_arrived(session, started_at) and not loop.on_hold(session):
            wake_producer(session_id)


def _opened_despite_the_stop(session: Session) -> bool:
    """Whether a chat opened for another product as this one stopped on a failure."""
    try:
        return own_chats.open_waiting(session)
    except Exception:
        logger.exception("No chat opened for another product as %s stopped", session.pk)
        return False


# What a producer copy writes as it lets go of its session.
LET_GO = {"producer_copy": None, "producer_beat_at": None}


def _producer_dead_since() -> datetime:
    """A working producer copy not heard from since this time has died."""
    return timezone.now() - timedelta(seconds=settings.PRODUCER_DEAD_AFTER_SECONDS)


def _step_dead_since() -> datetime:
    """A scene step taken but not heard from since this time has died with its worker."""
    return timezone.now() - timedelta(seconds=settings.STEP_DEAD_AFTER_SECONDS)


def _still_holds(session_id: str, copy: UUID) -> bool:
    return Session.objects.filter(pk=session_id, producer_copy=copy).exists()


def _take_the_session(session: Session) -> UUID | None:
    """Take the session for this copy of the producer, and give the copy's name. A copy is
    sent again whenever the last one hasn't been seen for a while, and one waiting in a full
    queue isn't seen, so two copies can be sent to one session (fix triage DW-bug-1). Only one
    works: this one quits, giving None, while another working copy's heartbeat is recent, or
    once the producer has stopped since this copy was sent. The developer is told it quit."""
    copy = uuid4()
    now = timezone.now()
    free = Session.objects.filter(
        pk=session.pk, producer_running=True, deleted_at__isnull=True
    ).filter(Q(producer_copy__isnull=True) | Q(producer_beat_at__lt=_producer_dead_since()))
    # A copy that stopped mid-turn never said it went idle: it did at its last heartbeat.
    loop.idle_since_its_copy_stopped(free)
    taken = free.update(producer_copy=copy, producer_beat_at=now, producer_seen_at=now)
    if taken:
        return copy
    working = Session.objects.filter(pk=session.pk, producer_running=True).exists()
    notices.record(
        session,
        notices.SECOND_COPY_QUIT,
        "A second copy of the producer quit as it started: "
        + (
            "another copy is working in the session."
            if working
            else "the producer had already stopped, with nothing left to do."
        ),
        Message.Level.INFO,
    )
    return None


def _work_until_it_stops(session: Session, copy: UUID) -> None:
    """The producer only stops once it has read everything the user sent and every scene
    step's result: a message that arrives as it replies is an interrupt, and it works on that
    too. A turn the safety filter stopped is taken again after each wait of
    PRODUCER_FILTER_RETRY_SECONDS, the last time with a note to carry on; past them, the
    filter's error is raised. Each retry is recorded. A copy that no longer holds the session
    (`copy`), as when its heartbeat stalled and another copy took over, stops before its
    next turn, and the developer is told."""
    waits = settings.PRODUCER_FILTER_RETRY_SECONDS
    retried = 0
    while True:
        if not _still_holds(str(session.pk), copy):
            notices.record(
                session,
                notices.SECOND_COPY_QUIT,
                "A producer copy stopped before its next turn: another copy took the session "
                "over after its heartbeat went unseen.",
                Message.Level.INFO,
            )
            return
        taken = _turns_taken(session)
        try:
            end = _work_on(session, copy)
        except BlockedBySafetyFilter as error:
            # Each turn the filter stops gets its own retries: one taken since the last stop
            # starts them afresh.
            if _turns_taken(session) > taken:
                retried = 0
            if retried == len(waits):
                raise
            notices.record(
                session,
                notices.PRODUCER_RETRIED,
                f"The safety filter stopped the producer's turn ({error}), so it is taken again "
                f"in {waits[retried]:g} s (retry {retried + 1} of {len(waits)}).",
                Message.Level.INFO,
            )
            # The heartbeat beats on its own thread meanwhile, so the producer isn't taken
            # for dead.
            time.sleep(waits[retried])
            retried += 1
            if retried == len(waits):
                SystemNote.objects.create(
                    session=session, kind=SystemNote.Kind.FILTER_RETRY, text=FILTER_RETRY_NOTE
                )
            continue
        retried = 0
        if _stop_unless_theres_more_to_read(str(session.pk), end, copy):
            return


def _turns_taken(session: Session) -> int:
    """How many of the producer's turns its model answered in the session so far."""
    return ModelCall.objects.filter(
        session=session, purpose=PRODUCER.purpose, outcome=ModelCall.Outcome.SUCCEEDED
    ).count()


def _work_on(session: Session, copy: UUID) -> loop.WorkEnd:
    """Keep any page the shop owner pasted in the page panel and assemble the ad again with any
    version they swapped in from a scene's card, then let the producer work on what they
    sent, a scene step's result, the shop owner's pause or the swap.
    Gives the number of the last message read."""
    page_panel.take_pastes(session)
    if (read := own_chats.open_after_a_filter_stop(session)) is not None:
        # The stopped ad isn't carried on with: the owner moved on to another product.
        return loop.WorkEnd(read, withdrawn_wake=True)
    card_picks.assemble_after_swaps(session)
    end = loop.run(
        PRODUCER,
        session,
        woken_by=_woken_by(session),
        before_turn=_AppCalls(),
        before_reply=partial(publish_first_joins, session, producer_copy=copy),
    )
    own_chats.open_waiting(session)
    return end


class _AppCalls:
    """The calls the app makes for the Producer before its turns, with the session row locked:
    looking at new links, reading the owner's product link, and handing over a page whose read
    the owner's message overtook. While that page is still being read, the last one waits for
    it, so it comes only as a run starts with nothing unread: the owner is answered by then."""

    def __init__(self) -> None:
        self._starting = True

    def __call__(self, session: Session) -> ToolCall | None:
        starting, self._starting = self._starting, False
        if session.paused_at is not None:
            return None
        call = other_products.look_at_new_links(session) or producer_page.start_owner_link(session)
        if call is not None:
            return call
        unread = session.messages.filter(
            role=Message.Role.USER, seq__gt=session.producer_read_up_to
        )
        if page_reads.ready(session) or (starting and not unread.exists()):
            return page_reads.follow_up(session)
        return None


def _woken_by(session: Session) -> list[str]:
    """The scene steps that finished since the producer last read them, by name."""
    unread = loop.unread_steps(PRODUCER, session).select_related("scene__job")
    numbered_ads = session.jobs.count() > 1
    return [
        _step_name(step, numbered_ads=numbered_ads) for step in unread.order_by("finished_at", "id")
    ]


def _stop_unless_theres_more_to_read(session_id: str, end: loop.WorkEnd, copy: UUID) -> bool:
    """Mark the producer stopped, unless the user said something after the messages up to
    `read_up_to` it was last given, sent a pasted page code hasn't looked at, or a scene
    step's result would wake it (see _a_result_wakes_it) or the shop owner paused and it
    hasn't been given that, or it is nudged to carry on with the ad it left unfinished (see
    _nudge). While the shop owner's pause holds it always stops. Both happen under the
    session's lock, which a message sent and a step finished take before
    they look for a producer, so each is either found here or starts a new producer itself."""
    with transaction.atomic():
        session = Session.objects.select_for_update().get(pk=session_id)
        # Paused, it reads nothing more: what came meanwhile waits for the owner's next word.
        if session.paused_at is None and _more_to_read(session, end):
            return False
        # A copy another took over from leaves the session to it.
        if session.producer_copy != copy:
            return True
        # Let go of the session in the same statement, so the next copy sent can take it.
        Session.objects.filter(pk=session_id).update(producer_running=False, **LET_GO)
        return True


def _more_to_read(session: Session, end: loop.WorkEnd) -> bool:
    """Whether something the producer hasn't read yet keeps it working (see
    _stop_unless_theres_more_to_read)."""
    if session.messages.filter(role=Message.Role.USER, seq__gt=end.read_up_to).exists():
        return True
    if page_panel.unlooked_at(session).exists():
        return True
    if session.tool_calls.filter(
        call_id__startswith=AUTOMATIC_PAGE_CALL, finished_at__isnull=True
    ).exists():
        return True
    if page_reads.owed(session) is not None:
        return True
    # On hold, only the shop owner wakes it: a step's result and the pause's note wait for
    # their next word, and no Nudge is given (spec #1183).
    held = session.on_hold_since is not None
    if not held and _a_result_wakes_it(session):
        return True
    # The note of a pause pressed, or a version swapped in from a card, while it worked.
    if (not held and loop.unread_pause_notes(session).exists()) or loop.unread_swap_notes(
        session
    ).exists():
        return True
    if session.system_notes.filter(
        kind__in=[SystemNote.Kind.PLANNER_TIMEOUT, SystemNote.Kind.NOTE_WAITING],
        read_at__isnull=True,
    ).exists():
        return True
    return not end.withdrawn_wake and _nudge(session)


def _a_result_wakes_it(session: Session) -> bool:
    """A completed step wakes the Producer immediately."""
    return loop.unread_steps(PRODUCER, session).exists()


def _review_result_arrived(session: Session, since: datetime) -> bool:
    """Only recover wakes missed by this copy, without retrying indefinitely on the same result."""
    jobs = (
        loop.unread_steps(PRODUCER, session)
        .filter(kind__in=one_agent_scenes.MAKING_STEPS, finished_at__gte=since)
        .values("scene__job_id")
    )
    return any(awaits_first_review(session, job) for job in session.jobs.filter(pk__in=jobs))


def _nudge(session: Session) -> bool:
    """Nudge the producer to carry on, with a system note naming what is left, when it is about
    to stop with an ad unfinished and no step or owner input pending for it (spec #272, 2a).
    The chat isn't paused or held. The nudge limit starts over with the latest owner message
    or completed work on an unfinished join.
    Each nudge and stop is recorded. Called under the session's lock."""
    spoke = session.messages.filter(role=Message.Role.USER).order_by("seq").last()
    since = spoke.created_at if spoke is not None else session.created_at
    if _chat_is_waiting(session, since) or own_chats.handed_over_since(session, since):
        return False
    left = _whats_left(session, since)
    if left is None:
        return False
    # Give each completed filming attempt its own chance to move the plan on. A reply
    # alone does not resolve an unfilmable shot in an approved first build.
    progress = max(since, left.join_progress or since)
    nudges = list(session.system_notes.filter(kind=SystemNote.Kind.NUDGE, created_at__gt=progress))
    if (
        nudges
        and left.join_progress is None
        and not session.tool_calls.filter(
            agent=PRODUCER.name, created_at__gt=nudges[-1].created_at
        ).exists()
    ):
        return False
    if len(nudges) >= settings.PRODUCER_MOST_NUDGES:
        if nudges:
            last = nudges[-1].created_at
            said = session.messages.filter(
                role=Message.Role.AGENT, created_at__gt=last, text__gt="", first_reply=False
            ).exists()
            notices.record(
                session,
                notices.PRODUCER_NUDGED,
                f"The producer stopped again after {len(nudges)} nudges with {left.for_producer} "
                "still unmade, so it is left stopped.",
                Message.Level.INFO,
            )
            if left.join_progress is not None:
                loop.say_it_stopped(
                    session,
                    f"I couldn't finish {left.for_producer}.",
                    f"The producer stopped with {left.for_producer} unmade after "
                    f"{len(nudges)} nudges.",
                )
            elif not said:
                loop.say_it_stopped(
                    session,
                    f"I stopped before {left.for_owner}. Send me any message and I'll pick it up.",
                    f"The producer stopped with {left.for_producer} unmade, after {len(nudges)} "
                    "nudges.",
                )
        return False
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NUDGE,
        text=(
            f"{left.for_producer[:1].upper()}{left.for_producer[1:]} "
            f"{'aren' if left.many else 'isn'}'t made yet. That work is idle and needs no input "
            "from the shop owner. Carry on, or tell the shop owner in one short message why you "
            "can't."
        ),
    )
    notices.record(
        session,
        notices.PRODUCER_NUDGED,
        f"The producer went to stop with {left.for_producer} unmade and nothing waiting, so it "
        f"was nudged to carry on (nudge {len(nudges) + 1} of {settings.PRODUCER_MOST_NUDGES}).",
        Message.Level.INFO,
    )
    return True


class _Left(NamedTuple):
    """What of the ad isn't made yet: for the producer ("scene 4's clip"), for the shop owner
    ("scene 4 was made"), and whether it is more than one thing."""

    for_producer: str
    for_owner: str
    many: bool
    join_progress: datetime | None = None


def _whats_left(session: Session, since: datetime) -> _Left | None:
    """Unmade work the Producer can start in each ad."""
    jobs = list(session.jobs.order_by("number"))
    if not jobs:
        return None
    waiting = set(
        SceneStep.objects.filter(
            scene__job__session=session, status=SceneStep.Status.RUNNING
        ).values_list("scene__job_id", flat=True)
    )
    left = [
        part
        for job in jobs
        if job.pk not in waiting
        and not notices.asked_since(job.ad_warnings, since)
        and not awaiting_replan_go(job, session)
        and (part := _left_for_ad(session, job, numbered_ads=len(jobs) > 1))
    ]
    if not left:
        return None
    if len(left) == 1:
        return left[0]
    return _Left(
        _listed([part.for_producer for part in left]),
        _listed([part.for_owner for part in left]),
        many=True,
        join_progress=max(
            (part.join_progress for part in left if part.join_progress is not None), default=None
        ),
    )


def _left_for_ad(session: Session, job: Job, *, numbered_ads: bool) -> _Left | None:
    scenes = list(job.scenes.order_by("number"))
    ad = f"ad {job.number}" if numbered_ads else "the ad"
    if not scenes:
        return _Left(f"{ad}'s plan", f"{ad} was planned", many=False)
    # With filming switched off for a pictures-only test, a scene with its picture is done.
    if settings.STOP_BEFORE_FILMING or all(tool.name != "film" for tool in PRODUCER.tools):
        missing = [
            scene.number
            for scene in scenes
            if scene.kind != Scene.Kind.TEXT
            and scene.owner_video is None
            and scene.current_picture() is None
        ]
        prefix = f"{ad}, " if numbered_ads else ""
        if not missing:
            return None
        if len(missing) == 1:
            scene = f"{prefix}scene {missing[0]}"
            return _Left(f"{scene}'s starting picture", f"{scene}'s picture was made", many=False)
        named = f"{prefix}scenes {listed_numbers(missing)}"
        return _Left(f"the starting pictures of {named}", f"{named} had pictures", many=True)
    unmade = [scene.number for scene in scenes if scene.status != Scene.Status.FINISHED]
    if not unmade:
        if (approved := _production_since(job)) is not None and not _joined_since(job, approved):
            finished = (
                SceneStep.objects.filter(scene__job=job, finished_at__gte=approved)
                .exclude(status=SceneStep.Status.CANCELLED)
                .order_by("-finished_at")
                .values_list("finished_at", flat=True)
                .first()
            )
            return _Left(
                f"{ad}'s finished video",
                f"{ad} was joined",
                many=False,
                join_progress=finished or approved,
            )
        if awaits_first_review(session, job):
            return _Left(f"the review of {ad}", f"the review of {ad} was finished", many=False)
        return None
    prefix = f"{ad}, " if numbered_ads else ""
    if len(unmade) == 1:
        scene = f"{prefix}scene {unmade[0]}"
        return _Left(f"{scene}'s clip", f"{scene} was made", many=False)
    named = f"{prefix}scenes {listed_numbers(unmade)}"
    return _Left(f"the clips of {named}", f"{named} were made", many=True)


def _production_since(job: Job) -> datetime | None:
    """The approved plan's first build, or the approved replacement of a length replan."""
    if job.session is None or not (job.chosen_plan or {}).get("idea"):
        return None
    replan = job.tool_calls.filter(asked_about=REPLAN_GO, answer="made").last()
    if replan is not None:
        if awaiting_replan_go(job, job.session):
            return None
        return replan.created_at
    return job.created_at


def _joined_since(job: Job, since: datetime) -> bool:
    # Rejoining an unchanged approved plan can reuse an older version without creating a row.
    return (
        job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD, created_at__gt=since).exists()
        or job.tool_calls.filter(tool="assemble_ad", answer="made", created_at__gt=since).exists()
    )


def _chat_is_waiting(session: Session, since: datetime) -> bool:
    """The shared conditions that can hold work in every ad."""
    if loop.paused(session) or loop.on_hold(session):
        return True
    return owner_waiting.asks_the_owner(session, since)


@contextmanager
def _beating(every_seconds: float, beat: Callable[[], object], what: str) -> Iterator[None]:
    """Say something is still alive by calling `beat` every `every_seconds`, for as long as
    the block runs. Beats on its own thread, so on its own database connection, which it
    closes."""
    stop = threading.Event()

    def beating() -> None:
        try:
            while not stop.wait(every_seconds):
                # One beat that fails mustn't stop the rest: what stops beating is taken for
                # dead while it still works.
                try:
                    beat()
                except Exception:
                    logger.exception("%s's heartbeat failed", what)
                    connection.close()
        finally:
            connection.close()

    thread = threading.Thread(target=beating, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def wake_producer(session_id: str) -> None:
    """Start the producer in the session, unless one is already working there. A working
    producer reads what the user sent when its model call returns, so it isn't started
    twice. A copy working is judged by its own heartbeat: one that went silent has died, and
    is started again. A copy sent but not started yet may wait in a full queue for a while,
    so it is only sent again once PRODUCER_UNSTARTED_AFTER_SECONDS pass, in case it was lost
    (fix triage DW-bug-1). While the shop owner's pause holds nothing starts it: their own
    message or plan card answer ends the pause first (spec #1183)."""
    with transaction.atomic():
        session = Session.objects.select_for_update().get(pk=session_id)
        if session.deleted_at is not None or _filter_stop_waits_for_owner(session):
            return
        if session.paused_at is not None:
            # A copy working or on its way stops by itself on seeing the pause.
            if session.producer_running and not _a_copy_is_on_its_way(session):
                session.producer_running = False
                session.producer_copy = None
                session.producer_beat_at = None
                session.save(update_fields=["producer_running", *LET_GO])
            return
        if session.producer_running and _a_copy_is_on_its_way(session):
            return
        session.producer_running = True
        session.producer_seen_at = timezone.now()
        session.save(update_fields=["producer_running", "producer_seen_at"])
        transaction.on_commit(lambda: run_producer.delay(session_id))


def waits_for_a_new_message(session: Session) -> bool:
    """Whether the producer stopped on a safety block and only a new message from the shop
    owner starts it again: Send now on a message already waiting can't."""
    return _filter_stop_waits_for_owner(session)


def _filter_stop_waits_for_owner(session: Session) -> bool:
    """A scene finishing after an exhausted safety block can't start more producer work.
    The owner's next message clears this wait without any separate session lock (#628)."""
    last = session.messages.filter(role=Message.Role.USER).order_by("seq").last()
    since = last.created_at if last is not None else session.created_at
    return any(
        warning.get("kind") == notices.AD_BLOCKED_BY_FILTER.name
        and datetime.fromisoformat(warning["at"]) > since
        for warning in notices.warnings_for(session)
    )


def _a_copy_is_on_its_way(session: Session) -> bool:
    """Whether a producer copy works in the session, or was sent recently enough that it
    may still be waiting in the queue."""
    if session.producer_copy is not None:
        beat = session.producer_beat_at
        return beat is not None and beat > _producer_dead_since()
    unstarted_after = timedelta(seconds=settings.PRODUCER_UNSTARTED_AFTER_SECONDS)
    sent = session.producer_seen_at
    return sent is not None and sent > timezone.now() - unstarted_after


# Which Postgres advisory lock stands for "one session works at a time". Any number will
# do, as long as nothing else takes the same one.
ONE_AT_A_TIME_LOCK = 1


def hold_one_at_a_time_lock() -> None:
    """Wait for, then hold until the transaction ends, the lock every message sent takes
    before it looks for another busy session. Two messages sent to two sessions at the same
    moment then look one after the other, so they can't both start a producer."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [ONE_AT_A_TIME_LOCK])


def working_chats(chats: QuerySet[Session]) -> QuerySet[Session]:
    """The chats among `chats` that are working, the one definition both the one-at-a-time
    rule and the chats-at-once limit (accounts/ad_limit.py) read. A producer marked running
    counts however long ago it was seen: one that died is always started again, so it works
    or soon will. A running scene step or background page read only counts while its
    heartbeat is recent. A deleted chat never counts, and a chat
    waiting for its owner's answer isn't working."""
    since = _step_dead_since()
    steps = SceneStep.objects.filter(status=SceneStep.Status.RUNNING, seen_at__gt=since).values(
        "tool_call__session"
    )
    watches = (
        page_video_watch.accepted_watches()
        .filter(
            status=PageVideoWatch.Status.RUNNING, seen_at__gt=since, product__session__isnull=False
        )
        .values("product__session")
    )
    customer_photos = (
        page_customer_photos.accepted_runs()
        .filter(
            status=PageCustomerPhotoRun.Status.RUNNING,
            seen_at__gt=since,
            product__session__isnull=False,
        )
        .values("product__session")
    )
    # A chat stopped as another opened in its place only finishes what it last asked about its
    # page, so that holds no place.
    left = OtherProduct.objects.filter(
        state=OtherProduct.State.OPENED, session__paused_at__isnull=False
    ).values("session")
    return chats.filter(deleted_at__isnull=True).filter(
        Q(producer_running=True)
        | Q(pk__in=steps)
        | ((Q(pk__in=watches) | Q(pk__in=customer_photos)) & ~Q(pk__in=left))
    )


def another_session_is_busy(session: Session) -> bool:
    """Whether a session other than `session` is working (working_chats), so `session`
    mustn't start. Never, with ONE_AD_AT_A_TIME off, as for a run of several ads at once."""
    if not settings.ONE_AD_AT_A_TIME:
        return False
    return working_chats(Session.objects.exclude(pk=session.pk)).exists()


def _made_for_the_scene_before(number: int) -> str:
    """What the producer is told of a clip step's clip made for its scene as it was before a
    plan edit."""
    return (
        f"It was made for scene {number} as it was before the plan changed, so it is stale "
        f"and scene {number} isn't finished: make its stale steps again if the scene needs them."
    )


@dataclass(frozen=True)
class StepWork:
    """What one kind of scene step does: the work itself, and what the producer is told when
    it finishes. The chat shows none of what a step makes when it finishes: filming posts the
    starting picture it films (#1970), and a clip is posted when the Producer keeps it."""

    # Gives what it made.
    make: Callable[[SceneStep], ProducedItem | None]
    finished: Callable[[SceneStep, ProducedItem | None], str | loop.ToolResult]
    pictures: Callable[[SceneStep, ProducedItem | None], Sequence[Image | Shown]] | None = None


def _retired_step(step: SceneStep) -> ProducedItem | None:
    """Old producer steps cannot submit work after their provider path was retired."""
    post_notice(
        step.scene.job,
        notices.RETIRED_STEP_REFUSED,
        f"Scene {step.scene.number}'s {step.kind} step belongs to the retired scene-agent "
        "path, so it was not run.",
        Message.Level.PROBLEM,
        scene=step.scene.number,
    )
    raise ClipFailed("this scene step was retired; ask the Producer to remake the scene")


RETIRED_STEP = StepWork(
    make=_retired_step,
    finished=lambda _step, _made: "",
)


STEP_WORK: dict[str, StepWork] = {
    SceneStep.Kind.DRAW_SCENE_PICTURE: StepWork(
        make=one_agent_pictures.starting_picture_work,
        finished=one_agent_scenes.finished,
        pictures=one_agent_scenes.pictures,
    ),
    SceneStep.Kind.END_SCENE_PICTURE: StepWork(
        make=one_agent_pictures.make_end,
        finished=one_agent_pictures.end_finished,
    ),
    SceneStep.Kind.FILM_SCENE: StepWork(
        make=one_agent_filming.film,
        finished=one_agent_filming.finished,
    ),
}


def _step_name(step: SceneStep, *, numbered_ads: bool = False) -> str:
    """Such as "scene 1's starting picture"."""
    prefix = f"ad {step.scene.job.number}, " if numbered_ads else ""
    return f"{prefix}scene {step.scene.number}'s {STEP_NAMES.get(step.kind, 'earlier work')}"


def _scene_agent_children() -> QuerySet[SceneStep]:
    """Render and Scribe checkpoints run inside their scene agent or film step.

    Early H3 workers could leave these children marked running. Their parent resumes
    the paid work; dispatching a child as a producer step would retire it by mistake.
    """
    return SceneStep.objects.filter(
        Q(tool_call__agent_fix__step__kind=HISTORICAL_SCENE_WORK)
        | Q(tool_call__scene_steps__kind=SceneStep.Kind.FILM_SCENE),
        kind__in=[SceneStep.Kind.CLIP, SceneStep.Kind.TRANSCRIPT],
    )


@shared_task
def run_scene_step(step_id: int, *, resume_from: str | None = None) -> None:
    """Do a scene step's work in the background, then have the producer told: it reads the
    result on its next turn. See `_finish` for how the chat's Producer is woken."""
    step = SceneStep.objects.select_related("scene__job", "tool_call__session").get(pk=step_id)
    if step.tool_call.session.deleted_at is not None:
        return
    # Celery may hand a step out again after a crash. One that has finished or failed since
    # is left as it is, so nothing is shown or paid for twice; so is one the shop owner's
    # pause cancelled before it was taken.
    if step.status != SceneStep.Status.RUNNING:
        return
    # Taken: from now on its heartbeat says whether it is alive (see fail_dead_steps). Only
    # while it is still running, in one statement, so a pause cancelling it at the same
    # moment either cancels it first, and it is left, or finds it taken, and keeps it.
    # Only if no copy that is still alive has taken it: the broker hands out again a task
    # still unfinished after its visibility timeout, and that second copy would pay for
    # everything again beside the first (fix triage DW1). Every step sent again on purpose
    # is untaken first; one whose copy stopped beating died with its worker.
    now = timezone.now()
    available = Q(taken_at__isnull=True) | Q(seen_at__lt=_step_dead_since())
    if resume_from is not None:
        available |= Q(taken_at=resume_from, kind=SceneStep.Kind.FILM_SCENE)
    if not SceneStep.objects.filter(
        available,
        pk=step_id,
        status=SceneStep.Status.RUNNING,
    ).update(taken_at=now, seen_at=now):
        taken_at = (
            SceneStep.objects.filter(pk=step_id, status=SceneStep.Status.RUNNING)
            .values_list("taken_at", flat=True)
            .first()
        )
        if taken_at is not None:
            post_notice(
                step.scene.job,
                notices.SECOND_COPY_QUIT,
                f"A second copy of {_step_name(step)} quit as it started: another copy took "
                f"it at {taken_at.isoformat()} and is still working on it.",
                Message.Level.INFO,
                scene=step.scene.number,
            )
        return
    resumed = step.taken_at is not None
    step.taken_at = now
    session = step.tool_call.session
    work = STEP_WORK.get(step.kind, RETIRED_STEP)
    # Every failure sent to Sentry while it works names its scene and step.
    with (
        monitoring.working_on(
            session=str(session.pk), ad=session.name, scene=step.scene.number, step=step.kind
        ),
        side_check.worker_pickup(resumed),
    ):
        _do_the_work(step, session, work)


def _do_the_work(step: SceneStep, session: Session, work: StepWork) -> None:
    """A taken scene step's work, then its finish, or its failure or question, told."""
    step_id = step.pk
    try:
        # Its trace part is open until the step is finished, so it shows what was handed back.
        with tracing.scene_step(
            kind=step.kind,
            scene=step.scene.number,
            session_id=str(session.pk),
            ad=loop.traced_ad(session, step.scene.job),
            trace_id=step.tool_call.trace_id,
            parent_id=step.tool_call.observation_id,
        ) as traced:
            # Before the work, so a step that fails still shows what it was asked.
            _asked(traced, step, prompt="")
            with (
                _beating(
                    settings.STEP_HEARTBEAT_SECONDS,
                    # Only while this copy holds it, so a copy another took over from can't
                    # keep it looking alive.
                    lambda: SceneStep.objects.filter(pk=step_id, taken_at=step.taken_at).update(
                        seen_at=timezone.now()
                    ),
                    f"Scene step {step_id}",
                ),
                charged_to(
                    step.tool_call, save_picture_intent=step.kind in one_agent_scenes.MAKING_STEPS
                ),
                # A step's models are never asked again, even when the step runs inside the
                # producer's tool call that started it, as with a worker in the same process.
                asking_again(False),
            ):
                if (
                    step.kind in one_agent_scenes.MAKING_STEPS
                    and step.tool_call.model_calls.filter(outcome=ModelCall.Outcome.STARTED)
                    # These edits recover their own interrupted request and keep a fallback.
                    .exclude(
                        purpose__in=(
                            customer_face.SWAP_PURPOSE,
                            photo_polish.PURPOSE,
                            photo_polish.SIDE_PURPOSE,
                            shot_side_after_draw.PURPOSE,
                            *zoom_after_draw.PICTURE_PURPOSES,
                        )
                    )
                    .exclude(
                        shot_side_after_draw.REDRAW_REQUEST,
                        purpose=one_agent_scenes.PRODUCT_SHOT_TOOL,
                    )
                    .exists()
                ):
                    raise DrawRequestInterrupted
                with checked_before_paid_work(pause.stop_before_paid_work(step)):
                    made = work.make(step)
            # Again once the work has written the prompt its model was given.
            _asked(traced, step, prompt=_prompt_given(step))
            _finish(step, work, made, session, traced)
        tracing.flush()
    except pause.StoppedByPause as stopped:
        tracing.flush()
        with transaction.atomic():
            Job.with_dropped.select_for_update().get(pk=step.scene.job_id)
            if not _still_running(step):
                return
            _stop_for_the_pause(step, stopped)
    # Whatever stops the step, it isn't left running: the producer is told why.
    except Exception as error:
        refused = isinstance(error, loop.Refused) and step.kind in one_agent_scenes.MAKING_STEPS
        if not refused and not isinstance(error, EXPECTED_FAILURES):
            logger.exception("Scene step %s failed", step_id)
        tracing.flush()
        with transaction.atomic():
            if step.kind in one_agent_scenes.MAKING_STEPS:
                Job.with_dropped.select_for_update().get(pk=step.scene.job_id)
            if not _still_running(step):
                return
            if isinstance(error, loop.Refused):
                error.record_after_rollback()
            _fail(
                step,
                str(error) if refused else why_it_failed(error, "the step"),
                str(error) if refused else why_it_failed_plainly(error),
                owner_can_help=isinstance(error, ReferencePhotoUnusable),
            )
            if isinstance(error, DrawRequestInterrupted):
                post_notice(
                    step.scene.job,
                    notices.SCENE_DRAW_INTERRUPTED,
                    f"Scene {step.scene.number}'s picture request was interrupted before its "
                    "result was saved. It may have been billed. Tell me if you want another try.",
                    Message.Level.PROBLEM,
                    scene=step.scene.number,
                )
            _told_it_ended(step)


def _stop_for_the_pause(step: SceneStep, stopped: pause.StoppedByPause) -> None:
    """End a running step the shop owner's pause stopped before its next paid request
    (#1186): cancelled, as the pause cancels a step no worker took, with what it already
    made kept, and a result telling the producer how far it got, which it reads with its
    other results. The producer is woken only once the owner has written since: while the
    pause holds, nothing new is said."""
    step.status = SceneStep.Status.CANCELLED
    step.reason = str(stopped)
    step.finished_at = timezone.now()
    step.result = (
        f"Background step stopped by the shop owner's pause: {_step_name(step)}. "
        f"{stopped.how_far} Nothing more was asked for. {_ended_partway_ways_on(step)}"
    ).strip()
    if (run := step.tool_call.scene_run) is not None:
        step.result += one_agent_changes.result(run, step)
    step.save(update_fields=["status", "reason", "result", "finished_at"])
    if isinstance(stopped, pause.StoppedByDrop):
        # A dropped ad's step ends without a sound.
        return
    step_signals.say_stopped_by_pause(step, stopped.how_far)
    _told_it_ended(step)


def _asked(traced: tracing.Traced, step: SceneStep, *, prompt: str) -> None:
    """Record on a scene step's trace what it was asked, with the prompt its model was given."""
    tracing.step_asked(
        traced,
        kind=step.kind,
        scene=step.scene.number,
        line=step.line,
        note=step.note,
        prompt=prompt,
    )


def _prompt_given(step: SceneStep) -> str:
    """The prompt the scene step's work last sent a model, word for word, as its record keeps
    it: such as a starting picture's or a clip's. Blank for a step whose models are sent
    none, as a line's audio."""
    sent = (
        ModelCall.objects.filter(
            tool_call=step.tool_call,
            created_at__gte=step.taken_at,
            outcome=ModelCall.Outcome.SUCCEEDED,
            handoff__has_key="prompt",
        )
        .values_list("handoff", flat=True)
        .last()
    )
    return str(sent["prompt"]) if isinstance(sent, dict) else ""


# How the result of a step that finished while the work was on hold begins, for the producer.
FINISHED_ON_HOLD = "Finished while the work was on hold; not shown to the shop owner."


def _finish(
    step: SceneStep,
    work: StepWork,
    made: ProducedItem | None,
    session: Session,
    traced: tracing.Traced,
) -> None:
    """Show what a scene step made and finish it, then tell whoever started it."""
    # Shown and finished together, so a step run again never shows anything twice.
    with transaction.atomic():
        # The job, then the chat, as every writer of a plan locks them: a notice said
        # here locks the job after the chat's message, so the job is locked first.
        ad = Job.with_dropped.select_for_update().get(pk=step.scene.job_id)
        step.scene.refresh_from_db(fields=["number", "distance", "ends_on_end_picture"])
        # The plan's hands boxes follow scene numbers when an edit moves the scene.
        step.scene.job = ad
        # Failed as dead while it worked, as when its heartbeat stopped for a while: the
        # producer was told then, and its scene may be made again, so it is left failed.
        if not _still_running(step):
            return
        # A dropped ad's work is saved without a sound: nothing in the chat, no wake. So is
        # work that finishes while the shop owner's Pause holds it (spec #1183): its result
        # waits for the producer's next turn, which the owner starts. Looked at under the
        # chat's lock, which resume takes to end the hold.
        held = (
            Session.objects.select_for_update()
            .filter(pk=session.pk, on_hold_since__isnull=False)
            .exists()
        )
        silent = ad.dropped_at is not None or held
        step.status = SceneStep.Status.FINISHED
        # Inside the transaction: a picture's message plans its scene again.
        result = work.finished(step, made)
        if isinstance(result, loop.ToolResult):
            step.result = result.text
            step.pictures = [
                {"label": picture.label, "key": picture.key} for picture in result.pictures
            ]
        else:
            step.result = result
        if work.pictures is not None and isinstance(result, str):
            step.pictures = [
                {"label": picture.label, "key": picture.key}
                for picture in work.pictures(step, made)
            ]
        # A picture already in the chat (posted with show_pictures, or filmed) says its chat
        # picture number (#1424).
        step.pictures = messages.with_chat_picture_numbers(session, step.pictures)
        if not silent and (unseen := show_pictures.unposted(made)):
            # The owner can't see it yet: the Producer posts it if it wants them to (#1761),
            # and filming posts a starting picture (#1970).
            step.result = with_picture_answer_detail(step.result, unseen, separator=" ")
        if held:
            step.result = f"{FINISHED_ON_HOLD} {step.result}"
            # Looked at when the producer resumes the work (show_held_results).
            step.held_result = SceneStep.HeldResult.WAITING
        step.finished_at = timezone.now()
        step.save(update_fields=["status", "result", "pictures", "finished_at", "held_result"])
        tracing.handed_back(traced, step.result)
        # The producer wake commits with FINISHED so an interrupted dispatch can resume it.
        if not silent:
            wake_producer(str(session.pk))


class HeldResults(NamedTuple):
    """What resume did with the results that finished on hold, each as "scene N's work"."""

    shown: list[str]
    kept: list[str]
    # A new picture the chat didn't post, each as `show_pictures.unposted` says it (#1761).
    not_in_chat: list[str]


def show_held_results(session: Session) -> HeldResults:
    """Look once at each result that finished while the work was on hold, oldest first, as
    the producer resumes it (spec #1183, #1189). One whose scene is still in the ad's plan,
    whose plan and the ad's chosen plan are as when its step started, and that is still its
    scene's newest is shown as `_finish` would have shown it; any other stays saved, never
    shown. When code can't tell, it isn't shown. Called inside resume's transaction, with the
    session's ads and then the session locked (`lock_for_resume`), so the hold ends and every
    result is marked together."""
    looked = HeldResults([], [], [])
    waiting = (
        SceneStep.objects.select_for_update()
        .filter(tool_call__session=session, held_result=SceneStep.HeldResult.WAITING)
        .select_related("scene__job", "tool_call__session")
        .order_by("finished_at", "id")
    )
    for step in waiting:
        name = _step_name(step)
        made = _made_by(step)
        if (why := _why_not_shown(step, made)) is not None:
            step.held_result = SceneStep.HeldResult.KEPT
            looked.kept.append(name)
            post_notice(
                step.scene.job,
                notices.HELD_RESULT_KEPT,
                f"{name.capitalize()} finished while the work was on hold and isn't shown: "
                f"{why}. It stays saved.",
                Message.Level.INFO,
                scene=step.scene.number,
            )
        else:
            step.held_result = SceneStep.HeldResult.CARRIED_ON
            if unseen := show_pictures.unposted(made):
                looked.not_in_chat.append(unseen)
            else:
                looked.shown.append(name)
            # The chat posts nothing it made (#1970), but its card is told.
            step_signals.say_made(step)
        step.save(update_fields=["held_result"])
    return looked


def _made_by(step: SceneStep) -> ProducedItem | None:
    """The picture or clip a finished step made: its own, or for a film step, its clip
    step's, which runs under the same tool call."""
    return (
        ProducedItem.objects.filter(
            scene=step.scene,
            step__tool_call=step.tool_call,
            kind__in=[
                ProducedItem.Kind.STARTING_PICTURE,
                ProducedItem.Kind.END_PICTURE,
                ProducedItem.Kind.CLIP,
            ],
        )
        .order_by("-id")
        .first()
    )


def lock_for_resume(session_id: UUID) -> Session:
    """Lock the session's ads, then the session, as `_finish` locks an ad and then its chat,
    so resume can end the hold and show what finished on hold in one transaction."""
    list(Job.with_dropped.select_for_update().filter(session_id=session_id).order_by("pk"))
    return Session.objects.select_for_update().get(pk=session_id)


def _why_not_shown(step: SceneStep, made: ProducedItem | None) -> str | None:
    """Why a result that finished on hold isn't shown, or None when the work carries on
    unchanged."""
    scene = step.scene
    if scene.job.dropped_at is not None:
        return "its ad was dropped"
    if scene.removed_at is not None:
        return "its scene was removed from the plan"
    if made is None or not step.plan_at_start:
        return "code can't tell whether the plan changed since its step started"
    if scene.plan_print() != step.plan_at_start:
        return "the scene's plan or the ad's chosen plan changed since its step started"
    if scene.produced.filter(kind=made.kind, created_at__gt=made.created_at).exists():
        return "a newer one was made for the scene since"
    return None


def _still_running(step: SceneStep) -> bool:
    """Whether the step is still running, its row locked until the transaction ends, so it
    can't be failed as dead while it finishes, nor finished once it was."""
    if step.kind == HISTORICAL_SCENE_WORK:
        # Closing a historical attempt can restore scene fields, so take the ad lock first.
        Job.with_dropped.select_for_update().get(pk=step.scene.job_id)
    running = SceneStep.objects.select_for_update().filter(
        pk=step.pk, status=SceneStep.Status.RUNNING
    )
    if step.kind in one_agent_scenes.MAKING_STEPS:
        running = running.filter(taken_at=step.taken_at)
    return running.exists()


def _told_it_ended(step: SceneStep) -> None:
    """Tell the producer, which started it, that a step failed or stopped: it is woken to read
    it. Not for a dropped ad's step, which ends without a sound, nor while the work is on
    hold: the shop owner's next word starts it, and it reads the step then."""
    if _dropped(step) or loop.on_hold(step.tool_call.session):
        return
    wake_producer(str(step.tool_call.session_id))


def _dropped(step: SceneStep) -> bool:
    return Job.with_dropped.filter(pk=step.scene.job_id, dropped_at__isnull=False).exists()


# The producer's tool that makes each kind of scene step.


def _fail(
    step: SceneStep,
    reason: str,
    plainly: str | None,
    *,
    owner_can_help: bool = False,
    ended_partway: bool = False,
) -> None:
    """End the step failed for `reason` with what the producer is told as a tool's can't is
    (spec #247 point 8): why, then its ways on from here, `ways_on`, and those of a clip the
    step kept before it ended; and record that nothing was made and why, `plainly`, unless it
    was already (None): the shop owner is told only when they `owner_can_help`
    (step_signals.say_not_made). The run never stops on it."""
    step.status = SceneStep.Status.FAILED
    step.reason = reason
    step.finished_at = timezone.now()
    step.result = f"Background step failed: {_step_name(step)} couldn't be made: {reason}"
    if ended_partway:
        step.result += " " + _ended_partway_ways_on(step)
    step.result += _saved_clip_recovery(step)
    step.result += " Take a way on; tell the shop owner only if they can help."
    if step.kind == SceneStep.Kind.FILM_SCENE:
        filmed = AgentFixTry.objects.filter(tool_call=step.tool_call).first()
        if filmed is not None:
            step.result += one_agent_filming.retry_notes(step, filmed, finding=True)
        step.result += one_agent_filming.scene_now_line(step.scene, finishing=step)
    if step.kind in one_agent_scenes.MAKING_STEPS and (run := step.tool_call.scene_run) is not None:
        step.result += one_agent_changes.result(run, step)
    if step.kind == HISTORICAL_SCENE_WORK:
        _close_historical_step(step)
    step.save(update_fields=["status", "reason", "result", "finished_at"])
    if plainly is not None and not _dropped(step):
        step_signals.say_not_made(step, plainly, owner_can_help=owner_can_help)


def _saved_clip_recovery(step: SceneStep) -> str:
    """Tell the Producer how to keep a clip that predates the direct film step."""
    if step.kind != SceneStep.Kind.CLIP or AgentFix.objects.filter(step=step).exists():
        return ""
    clip = step.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("id").first()
    if clip is None:
        return ""
    return (
        f" Its clip (version {clip.version}) was saved before the step ended. If it still "
        f"matches the scene, keep it free with keep_try for scene {step.scene.number} with "
        "try_number 0."
    )


def _close_historical_step(step: SceneStep) -> None:
    """Close the saved attempt and undo tentative edits for which there is no clip."""
    runs = SceneAgentRun.objects.filter(agent_fix__step=step, finished_at__isnull=True)
    unfilmed = [
        run.pk for run in runs.select_related("agent_fix") if not asked_changes.made_clip(run)
    ]
    if unfilmed:
        scene = Scene.objects.select_for_update().get(pk=step.scene_id)
        restore_edits(scene, runs.filter(pk__in=unfilmed), {})
    runs.filter(reason="").update(reason=step.reason)
    runs.update(step_failed=True, finished_at=step.finished_at)
    AgentFix.objects.filter(step=step, finished_at__isnull=True).update(
        finished_at=step.finished_at
    )


def _ended_partway_ways_on(step: SceneStep) -> str:
    """The ways on from a step whose work stopped partway and can't be carried on, as a dead
    worker's (spec #247 point 8): start it again, or skip it, as a sentence to follow another."""
    number = step.scene.number
    if step.kind in (SceneStep.Kind.DRAW_SCENE_PICTURE, SceneStep.Kind.END_SCENE_PICTURE):
        return f"Call {step.tool_call.tool} again for scene {number} if it still needs a picture. "
    if step.kind == SceneStep.Kind.FILM_SCENE:
        return (
            f"Scene {number} has no completed clip from this attempt. Use film for another try "
            "only if the run has tries left and you can make a new clip without repeating a "
            "possibly billed request. "
            "Otherwise keep a usable take or give up. "
        )
    return f"Read the state of scene {number} and make its missing piece again."


@shared_task
def restart_dead_producers() -> None:
    """Start the producer again in every session where it died, so the session carries on
    without the user having to send anything. Run every minute."""
    running = Session.objects.filter(producer_running=True, deleted_at__isnull=True)
    for session_id in running.values_list("pk", flat=True):
        wake_producer(str(session_id))


def _end_stopped(
    steps: Iterable[SceneStep], reason: str, tell: Callable[[SceneStep], None] | None = None
) -> list[SceneStep]:
    """Fail abandoned work and tell the Producer so the ad can continue."""
    stopped = []
    for step in steps:
        try:
            with transaction.atomic():
                if not _still_running(step):
                    continue
                _fail(step, reason, "it was stopped partway.", ended_partway=True)
                if tell is not None:
                    tell(step)
        except Exception:
            logger.exception("Scene step %s couldn't be ended", step.pk)
            try:
                with transaction.atomic():
                    if not _still_running(step):
                        continue
                    _fail(step, reason, "it was stopped partway.", ended_partway=True)
                    post_notice(
                        step.scene.job,
                        notices.STEP_NOT_WRAPPED_UP,
                        f"{_step_name(step).capitalize()} stopped partway. Make it again.",
                        Message.Level.PROBLEM,
                        scene=step.scene.number,
                    )
                    if tell is not None:
                        tell(step)
            except Exception:
                logger.exception("Scene step %s couldn't be failed either", step.pk)
                continue
        stopped.append(step)
    return stopped


@shared_task
def run_page_video_watch(watch_id: int) -> None:
    page_video_watch.run(watch_id)


@shared_task
def run_page_customer_photos(run_id: int) -> None:
    page_customer_photos.run(run_id)


@shared_task
def fail_dead_steps() -> None:
    """Fail every scene step whose worker was killed: one taken, whose heartbeat hasn't been
    seen for STEP_FAILED_AFTER_SECONDS. Nothing else ever ends it, and while it runs its
    scene can't be made again (round 6). Its producer is told, as for any failed step, in
    the same transaction. Then pick up what else a stopped worker left. Run every minute."""
    dead_since = timezone.now() - timedelta(seconds=settings.STEP_FAILED_AFTER_SECONDS)
    dead = (
        SceneStep.objects.filter(
            status=SceneStep.Status.RUNNING,
            taken_at__isnull=False,
            seen_at__lt=dead_since,
            tool_call__session__deleted_at__isnull=True,
        )
        .exclude(pk__in=_scene_agent_children().values("pk"))
        .select_related("scene", "tool_call")
    )
    # A saved provider receipt lets a replacement worker recover this exact try. Claim it
    # using the prior worker's token. Keep taken_at set while queued so pausing cannot
    # cancel already paid work.
    paid_films = dead.filter(
        kind=SceneStep.Kind.FILM_SCENE,
    ).filter(
        Exists(one_agent_filming.submitted_films().filter(tool_call_id=OuterRef("tool_call_id")))
    )
    for pk, taken_at in paid_films.values_list("pk", "taken_at"):
        assert taken_at is not None
        with transaction.atomic():
            if dead.filter(pk=pk, taken_at=taken_at).update(seen_at=timezone.now()):
                transaction.on_commit(
                    partial(run_scene_step.delay, pk, resume_from=taken_at.isoformat())
                )
    _end_stopped(
        dead, "Its work stopped partway, and it was never heard from again.", _told_it_ended
    )
    _pick_up_what_a_stopped_worker_left()


def _pick_up_what_a_stopped_worker_left() -> None:
    """What isn't a taken step: page watches, customer photo reads, a pending Product card or
    size read that no worker is working on, and a step nobody took."""
    page_video_watch.recover()
    page_customer_photos.recover()
    product_card.resume_interrupted()
    product_look.resume_lost_sizes()
    _send_lost_steps_again()


def _send_lost_steps_again() -> None:
    """Send again every scene step that no worker took and that isn't in the queue any more. A
    worker that is killed keeps the tasks it had been handed but not started, and the queue
    gives them back only after its visibility timeout (12 hours).

    A live worker with all its places full can hold a step like that too. The copy then does
    nothing (run_scene_step lets one taker in). Copies can't pile up without end: a worker is
    handed only so many tasks, and once the workers hold no more, the next copy stays in the
    queue, and a step in the queue isn't sent again."""
    sent_before = timezone.now() - timedelta(seconds=settings.STEP_UNTAKEN_AFTER_SECONDS)
    untaken = SceneStep.objects.filter(
        status=SceneStep.Status.RUNNING,
        kind__in=STEP_WORK,
        taken_at__isnull=True,
        seen_at__lt=sent_before,
        tool_call__session__deleted_at__isnull=True,
    )
    if not untaken.exists():
        return
    in_queue = queued_steps.waiting()
    for pk in untaken.exclude(pk__in=in_queue).values_list("pk", flat=True):
        with transaction.atomic():
            # Sent now, so the next check, or one on another worker, leaves it alone.
            if untaken.filter(pk=pk).update(seen_at=timezone.now()):
                transaction.on_commit(partial(run_scene_step.delay, pk))


def carry_on_after_the_worker_starts() -> None:
    """Deal with whatever the last worker was doing when it stopped.

    Beside another live worker, one finishing its last tasks included, this does nothing:
    what is marked running may be that worker's, and would be made and paid for twice. If that
    worker dies later, the every-minute checks (fail_dead_steps, restart_dead_producers) find
    its Producers, its steps (taken or not), page watches, photo reads, and a pending Product
    card or size read. They miss a look line cut short, which the first drawing of the product
    writes, a "working on" line, which stays in the database but isn't shown, and a
    picture frame, which closed by itself within 3 minutes in the test of Dec 26 2026.

    A worker that starts alone knows nothing from before can still be running. Checkpointed
    scene steps resume; any remaining steps fail and their producer is told. Each producer that
    should be working starts straight away rather than once its heartbeat has been missed,
    unless another session started while the worker was down."""
    if live_workers.another_is_alive():
        logger.info("Another worker is alive, so this one leaves what is running to it")
        return
    page_video_watch.recover(worker_started=True)
    page_customer_photos.recover(worker_started=True)
    with transaction.atomic():
        hold_one_at_a_time_lock()
        step_lines.clear_abandoned_chat_lines()
        picture_progress.worker_restarted()
        visible = Session.objects.filter(deleted_at__isnull=True)
        sessions = set(visible.filter(producer_running=True).values_list("pk", flat=True))
        running = SceneStep.objects.filter(
            status=SceneStep.Status.RUNNING, tool_call__session__deleted_at__isnull=True
        )
        running.filter(pk__in=_scene_agent_children().values("pk")).update(
            status=SceneStep.Status.FINISHED
        )
        # A dropped ad's steps end as the drop cancels them, but a film already paid for,
        # which is still collected and saved without a sound.
        paid_films = one_agent_filming.submitted_films().filter(
            tool_call_id=OuterRef("tool_call_id")
        )
        running.filter(dropped_ads.cancellable(), scene__job__dropped_at__isnull=False).exclude(
            Exists(paid_films), kind=SceneStep.Kind.FILM_SCENE
        ).update(
            status=SceneStep.Status.CANCELLED,
            reason=dropped_ads.DROPPED_AT_RESTART,
            finished_at=timezone.now(),
        )
        resumable_kinds = one_agent_scenes.MAKING_STEPS
        resumable = running.filter(kind__in=resumable_kinds)
        for step_id, taken_at in resumable.values_list("pk", "taken_at"):
            if taken_at is not None:
                # The next worker can take the checkpoint. Pause still recognises it as
                # already started while it waits in the queue.
                resumable.filter(pk=step_id).update(
                    seen_at=_step_dead_since() - timedelta(microseconds=1)
                )
            else:
                resumable.filter(pk=step_id).update(taken_at=None, seen_at=timezone.now())
            transaction.on_commit(partial(run_scene_step.delay, step_id))
        stopped = _end_stopped(
            running.exclude(kind__in=resumable_kinds).select_related("scene", "tool_call"),
            "The worker restarted while it was being made.",
        )
        sessions.update(step.tool_call.session_id for step in stopped)
        for session in visible.filter(pk__in=sessions):
            if another_session_is_busy(session):
                continue
            # On hold, only an owner message it hasn't answered yet starts it again: one not
            # read, or one its unfinished calls were made for (spec #1183).
            if (
                session.on_hold_since is not None
                and not _owner_unanswered_on_hold(session)
                and not session.tool_calls.filter(
                    agent=PRODUCER.name, finished_at__isnull=True
                ).exists()
            ):
                Session.objects.filter(pk=session.pk).update(
                    producer_running=False, producer_seen_at=None, **LET_GO
                )
                continue
            # Not seen since the worker stopped, so wake_producer starts it again, and no
            # copy from before holds it.
            Session.objects.filter(pk=session.pk).update(producer_seen_at=None, **LET_GO)
            wake_producer(str(session.pk))
    product_card.resume_interrupted()
    product_look.resume_interrupted()


def _owner_unanswered_on_hold(session: Session) -> bool:
    """Whether the owner's newest message since the hold began has no reply of the
    producer's after it: the read mark can't say, as a turn moves it before its model call."""
    assert session.on_hold_since is not None
    newest = loop.owner_messages_since(session, session.on_hold_since).order_by("-seq").first()
    return newest is not None and not (
        session.messages.filter(role=Message.Role.AGENT, seq__gt=newest.seq)
        .exclude(text="")
        .exists()
    )


@worker_process_shutdown.connect
def _finish_what_the_process_reads(exitcode: int | None = None, **_: object) -> None:
    """A worker told to stop, as by a deploy, lets a Product card or size read under way finish.
    Its tasks are done by now, but these run in threads, which would end with the process."""
    finish_background_work(recycled=exitcode == EX_RECYCLE)


@worker_ready.connect
def _when_the_worker_starts(**_: object) -> None:
    # Said before asking, so of two workers starting at once neither takes the other's work.
    # The wait gives a live worker whose connection just dropped time to be seen again.
    if live_workers.say_this_worker_is_alive():
        time.sleep(live_workers.TAKE_BACK_SECONDS)
        carry_on_after_the_worker_starts()
    else:
        logger.error("Can't tell whether another worker is alive, so what is running is left alone")
    connection.close()
