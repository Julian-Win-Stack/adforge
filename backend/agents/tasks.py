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

from celery import shared_task
from celery.signals import worker_ready
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from adforge import monitoring, tracing
from adforge.retry import OutsideServiceDown
from chat import messages, picture_progress
from chat.models import Attachment, Message, Session
from gateway.gateway import asking_again, charged_to
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ClipFailed, Image, Shown, UnusableReply
from jobs import notices, owner_answers, product_card, stale, step_lines
from jobs.models import (
    AgentFix,
    AgentFixTry,
    Job,
    PageVideoWatch,
    ProducedItem,
    Product,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.notices import post_notice
from jobs.reference_photos import ReferencePhotoUnusable
from jobs.work import (
    agent_gave_up,
    carries_its_fix_on,
    end_the_agents_fixing,
    say_the_agent_gave_up,
    version_label,
)

from . import (
    card_picks,
    loop,
    one_agent_changes,
    one_agent_filming,
    one_agent_pictures,
    one_agent_scenes,
    page_panel,
    page_video_watch,
    plan_card,
    producer_page,
    scene_agent,
    step_signals,
)
from .loop import (
    EXPECTED_FAILURES,
    why_it_failed,
    why_it_failed_plainly,
)
from .models import AUTOMATIC_PAGE_CALL, REPLAN_GO, SystemNote
from .producer import PRODUCER, STEP_NAMES, producer_for
from .producer_common import _listed, listed_numbers
from .producer_versions import awaits_first_review, publish_first_joins
from .scene_agent.draw_starting_picture import DrawRequestInterrupted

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
    except UnusableReply as error:
        why = f"its AI model's answer couldn't be used ({error})"
    except OutsideServiceDown as error:
        why = f"the AI service stayed down after several tries ({error})"
    except Exception as error:
        logger.exception("The producer stopped in session %s", session_id)
        why = f"an unexpected error happened ({type(error).__name__}: {error})"
    else:
        return
    finally:
        tracing.flush()
    # No producer is working any more, so the next message starts one.
    with transaction.atomic():
        publish_first_joins(session, producer_copy=copy, review_interrupted=True)
        if (
            Session.objects.select_for_update()
            .filter(pk=session_id, producer_copy=copy, paused_at__isnull=True)
            .exists()
        ):
            _report_recoveries(session)
        loop.say_it_stopped(session, told, f"The producer stopped: {why}.", kind=kind)
        stopped = Session.objects.filter(pk=session_id, producer_copy=copy).update(
            producer_running=False, **LET_GO
        )
        # A result that arrived while this copy held the session could not wake it.
        if stopped and session.one_agent and _review_result_arrived(session, started_at):
            wake_producer(session_id)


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
    taken = (
        Session.objects.filter(pk=session.pk, producer_running=True, deleted_at__isnull=True)
        .filter(Q(producer_copy__isnull=True) | Q(producer_beat_at__lt=_producer_dead_since()))
        .update(producer_copy=copy, producer_beat_at=now, producer_seen_at=now)
    )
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
        session=session, purpose=producer_for(session).purpose, outcome=ModelCall.Outcome.SUCCEEDED
    ).count()


def _work_on(session: Session, copy: UUID) -> loop.WorkEnd:
    """Keep any page the shop owner pasted in the page panel and assemble the ad again with any
    version they swapped in from a scene's card, then let the producer work on what they
    sent, a scene step's result, the shop owner's pause or the swap.
    Gives the number of the last message read."""
    page_panel.take_pastes(session)
    card_picks.assemble_after_swaps(session)
    return loop.run(
        producer_for(session, legacy=PRODUCER),
        session,
        woken_by=_woken_by(session),
        before_turn=producer_page.start_owner_link,
        before_reply=partial(publish_first_joins, session, producer_copy=copy),
    )


def _woken_by(session: Session) -> list[str]:
    """The scene steps that finished since the producer last read them, by name."""
    unread = loop.unread_steps(producer_for(session), session).select_related("scene__job")
    numbered_ads = session.jobs.count() > 1
    return [
        _step_name(step, numbered_ads=numbered_ads) for step in unread.order_by("finished_at", "id")
    ]


def _stop_unless_theres_more_to_read(session_id: str, end: loop.WorkEnd, copy: UUID) -> bool:
    """Mark the producer stopped, unless the user said something after the messages up to
    `read_up_to` it was last given, sent a pasted page code hasn't looked at, or a scene
    step's result would wake it (see _a_result_wakes_it) or the shop owner paused and it
    hasn't been given that, or it is nudged to carry on with the ad it left unfinished (see
    _nudge). Both
    happen under the session's lock, which a message sent and a step finished take before
    they look for a producer, so each is either found here or starts a new producer itself."""
    with transaction.atomic():
        session = Session.objects.select_for_update().get(pk=session_id)
        if session.messages.filter(role=Message.Role.USER, seq__gt=end.read_up_to).exists():
            return False
        if page_panel.unlooked_at(session).exists():
            return False
        if session.tool_calls.filter(
            call_id__startswith=AUTOMATIC_PAGE_CALL, finished_at__isnull=True
        ).exists():
            return False
        if _a_result_wakes_it(session):
            return False
        # The note of a pause pressed, or a version swapped in from a card, while it worked.
        if loop.unread_pause_notes(session).exists() or loop.unread_swap_notes(session).exists():
            return False
        if session.system_notes.filter(
            kind__in=[SystemNote.Kind.PLANNER_TIMEOUT, SystemNote.Kind.NOTE_WAITING],
            read_at__isnull=True,
        ).exists():
            return False
        if not end.withdrawn_wake and _nudge(session):
            return False
        # A copy another took over from leaves the session to it.
        if session.producer_copy != copy:
            return True
        if not end.withdrawn_wake and not loop.paused(session):
            _report_recoveries(session)
        # Let go of the session in the same statement, so the next copy sent can take it.
        Session.objects.filter(pk=session_id).update(producer_running=False, **LET_GO)
        return True


def _a_result_wakes_it(session: Session) -> bool:
    """A result wakes the one agent immediately. For a legacy chat, a failure wakes it
    immediately and a success waits until no steps of that ad are running."""
    unread = loop.unread_steps(producer_for(session), session)
    if session.one_agent:
        return unread.exists()
    if unread.exclude(status=SceneStep.Status.FINISHED).exists():
        return True
    active_for_its_ad = SceneStep.objects.filter(
        scene__job_id=OuterRef("scene__job_id"), status=SceneStep.Status.RUNNING
    )
    return unread.filter(~Exists(active_for_its_ad)).exists()


def _review_result_arrived(session: Session, since: datetime) -> bool:
    """Only recover wakes missed by this copy, without retrying indefinitely on the same result."""
    jobs = (
        loop.unread_steps(producer_for(session), session)
        .filter(kind__in=one_agent_scenes.MAKING_STEPS, finished_at__gte=since)
        .values("scene__job_id")
    )
    return any(awaits_first_review(session, job) for job in session.jobs.filter(pk__in=jobs))


def _nudge(session: Session) -> bool:
    """Nudge the producer to carry on, with a system note naming what is left, when it is about
    to stop with an ad unfinished and no step or owner input pending for it (spec #272, 2a).
    The chat isn't paused or held. The nudge limit starts over with the latest owner message
    or completed replacement attempt. After go, a reply alone can't park a failed shot.
    Each nudge and stop is recorded. Called under the session's lock."""
    spoke = session.messages.filter(role=Message.Role.USER).order_by("seq").last()
    since = spoke.created_at if spoke is not None else session.created_at
    if _chat_is_waiting(session, since):
        return False
    active_recoveries = {} if session.one_agent else _active_recoveries(session, since)
    left = _whats_left(session, since)
    if left is None:
        return False
    # Give each completed filming attempt its own chance to move the plan on. A reply
    # alone does not resolve an unfilmable shot in an approved first build.
    progress = max([since, left.join_progress or since, *active_recoveries.values()])
    nudges = list(session.system_notes.filter(kind=SystemNote.Kind.NUDGE, created_at__gt=progress))
    if (
        nudges
        and not active_recoveries
        and left.join_progress is None
        and not session.tool_calls.filter(
            agent=producer_for(session).name, created_at__gt=nudges[-1].created_at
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
            if active_recoveries or left.join_progress is not None:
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
    last_reply = (
        session.messages.filter(role=Message.Role.AGENT, text__gt="", first_reply=False)
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if last_reply is not None:
        for step in _missing_for_chat(session).filter(
            scene__status=Scene.Status.PLANNED,
            finished_at__gt=since,
            producer_read_at__lt=last_reply,
        ):
            if not _after_go(step):
                waiting.add(step.scene.job_id)
    left = [
        part
        for job in jobs
        if job.pk not in waiting
        and not notices.asked_since(job.ad_warnings, since)
        and not _awaiting_replan_go(job, session)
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
    if session.one_agent and all(tool.name != "film" for tool in producer_for(session).tools):
        missing = [
            scene.number
            for scene in scenes
            if scene.kind != Scene.Kind.TEXT and scene.current_picture() is None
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


def _missing_clip_steps(steps: QuerySet[SceneStep]) -> QuerySet[SceneStep]:
    return steps.filter(
        kind=SceneStep.Kind.SCENE_AGENT,
        finished_at__isnull=False,
        result__contains=scene_agent.NO_USABLE_CLIP,
    )


def _missing_for_chat(session: Session) -> QuerySet[SceneStep]:
    return _missing_clip_steps(
        SceneStep.objects.filter(scene__job__session=session, scene__removed_at__isnull=True)
    ).select_related("scene__job")


def _production_since(job: Job) -> datetime | None:
    """The approved plan's first build, or the approved replacement of a length replan."""
    if job.session is None or not (job.chosen_plan or {}).get("idea"):
        return None
    replan = job.tool_calls.filter(asked_about=REPLAN_GO, answer="made").last()
    if replan is not None:
        if _awaiting_replan_go(job, job.session):
            return None
        return replan.created_at
    return job.created_at


def _is_owner_change(step: SceneStep) -> bool:
    return SceneAgentRun.objects.filter(agent_fix__step=step, asked_filing__isnull=False).exists()


def _joined_since(job: Job, since: datetime) -> bool:
    # Rejoining an unchanged approved plan can reuse an older version without creating a row.
    return (
        job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD, created_at__gt=since).exists()
        or job.tool_calls.filter(tool="assemble_ad", answer="made", created_at__gt=since).exists()
    )


def _after_go(step: SceneStep) -> bool:
    job = step.scene.job
    since = _production_since(job)
    return (
        since is not None
        and bool(step.scene.on_screen)
        and step.started_at >= since
        and not _joined_since(job, since)
        and not _is_owner_change(step)
    )


def failed_approaches(scene: Scene) -> list[SceneStep]:
    """A checked shot's failed filming approaches in the current approved build."""
    job = scene.job
    if job.session is not None and job.session.one_agent:
        return []
    since = _production_since(job)
    if not scene.on_screen or since is None or _joined_since(job, since):
        return []
    return _failed_approaches(scene, since)


def fallback_scenes(job: Job) -> dict[int, Scene]:
    """The text cuts standing in for failed filming until the ad reaches the owner."""
    if job.session is not None and job.session.one_agent:
        return {}
    scenes = list(job.scenes.filter(kind=Scene.Kind.TEXT))
    if not scenes:
        return {}
    since = _production_since(job)
    if since is None or (job.session is not None and _shown_since(job, job.session, since)):
        return {}
    return {scene.number: scene for scene in scenes if len(_failed_approaches(scene, since)) >= 3}


def fallback_signatures(scenes: dict[int, Scene]) -> dict[str, str]:
    return {
        str(scene.pk): "\n".join([scene.shows, *scene.owner_words]) for scene in scenes.values()
    }


def _failed_approaches(scene: Scene, since: datetime) -> list[SceneStep]:
    steps = (
        _missing_clip_steps(scene.steps.filter(started_at__gte=since))
        .annotate(
            owner_change=Exists(
                SceneAgentRun.objects.filter(
                    agent_fix__step_id=OuterRef("pk"), asked_filing__isnull=False
                )
            )
        )
        .filter(owner_change=False)
        .order_by("started_at", "pk")
    )
    return list(steps)


def _active_recoveries(session: Session, since: datetime) -> dict[UUID, datetime]:
    """The last unassembled recovery result for each ad still able to carry on."""
    active: dict[UUID, datetime] = {}
    for step in _missing_for_chat(session).order_by("-finished_at", "-pk"):
        job = step.scene.job
        if job.pk in active or notices.asked_since(job.ad_warnings, since):
            continue
        if _after_go(step):
            assert step.finished_at is not None
            active[job.pk] = step.finished_at
    return active


def recovery_state(session: Session, through: int) -> str:
    """Keep retry progress visible even after older tool turns have been folded."""
    if session.one_agent:
        return ""
    jobs = list(session.jobs.order_by("number"))
    owner_message = session.messages.filter(role=Message.Role.USER, seq__lte=through).last()
    since = owner_message.created_at if owner_message is not None else session.created_at
    lines: list[str] = []
    for job in jobs:
        started = _production_since(job)
        if started is None or notices.asked_since(job.ad_warnings, since):
            continue
        if _joined_since(job, started):
            continue
        for scene in job.scenes.order_by("number"):
            failed = _failed_approaches(scene, started)
            if not failed:
                continue
            last = failed[-1]
            name = f"Ad {job.number}, scene {scene.number}"
            if scene.kind == Scene.Kind.TEXT:
                words = " ".join(scene.owner_words)
                suffix = f" Keep the owner's exact words: {words}" if words else ""
                lines.append(
                    f"{name} needs its shop photo and moving words on the words page.{suffix}"
                )
            elif (
                scene.status == Scene.Status.PLANNED
                and not scene.steps.filter(status=SceneStep.Status.RUNNING).exists()
            ):
                next_action = (
                    f"plan replacement attempt {len(failed)} of 2"
                    if len(failed) < 3
                    else "both replacement attempts failed. Keep the same shot as a text-only cut"
                )
                lines.append(f"{name}: {next_action}. Last filming result: {last.result}")
    return "\n\nShot recovery:\n" + "\n".join(lines) if lines else ""


def _report_recoveries(session: Session) -> None:
    """Report recovered shots once, after the videos are delivered and no filming is running."""
    if (
        session.one_agent
        or SceneStep.objects.filter(
            scene__job__session=session, status=SceneStep.Status.RUNNING
        ).exists()
    ):
        return
    lines = []
    for job in session.jobs.order_by("number"):
        since = _production_since(job)
        if since is None or not _shown_since(job, session, since):
            continue
        if session.messages.filter(
            role=Message.Role.AGENT,
            created_at__gt=since,
            text__regex=rf"(^|\n)Ad {job.number} — ",
        ).exists():
            continue
        changes = []
        for scene in job.scenes.order_by("number"):
            failures = _failed_approaches(scene, since)
            if not failures:
                continue
            first = failures[0]
            run = SceneAgentRun.objects.filter(agent_fix__step=first).order_by("number").last()
            why = " ".join((first.reason or (run.reason if run else "")).split()).rstrip(".")
            if scene.kind == Scene.Kind.TEXT:
                change = "uses a shop photo with moving words"
            elif scene.start_photo is not None:
                change = f"was refilmed from shop photo {scene.start_photo}"
            else:
                change = (
                    f"was refilmed with a drawn starting picture showing {scene.shows.rstrip('.')}"
                )
            reason = f" {why}." if why else ""
            changes.append(f"Scene {scene.number} {change} after filming failed.{reason}")
        if changes:
            lines.append(f"Ad {job.number} — {' '.join(changes)}")
    if lines:
        messages.add(session, role=Message.Role.AGENT, text="\n".join(lines))


def _shown_since(job: Job, session: Session, since: datetime) -> bool:
    files = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD, created_at__gt=since)
    same_ad = Q(ad=job.number)
    if job.number == 1:
        same_ad |= Q(ad__isnull=True)
    return Attachment.objects.filter(
        same_ad,
        message__session=session,
        message__created_at__gt=since,
        message__role=Message.Role.AGENT,
        kind=Attachment.Kind.VIDEO,
        scene__isnull=True,
        file__in=files.values("file"),
    ).exists()


def _chat_is_waiting(session: Session, since: datetime) -> bool:
    """The shared conditions that can hold work in every ad."""
    if loop.paused(session) or loop.held_by_the_step_limit(session):
        return True
    if messages.page_panel_wanted(session) or plan_card.open_card(session) is not None:
        return True
    product = Product.objects.filter(session=session).first()
    return bool(
        product
        and (
            notices.asked_since(product.warnings, since)
            or (product.page_text and not product.photos.filter(from_video=None).exists())
        )
    )


def _awaiting_replan_go(job: Job, session: Session) -> bool:
    """Leave a saved replan with the owner until the Producer starts making it after a reply."""
    replan = job.tool_calls.filter(asked_about=REPLAN_GO, answer="made").last()
    if replan is None:
        return False
    reply = session.messages.filter(
        role=Message.Role.USER, created_at__gt=replan.created_at
    ).first()
    return (
        reply is None
        or not job.tool_calls.filter(
            answer="made",
            created_at__gt=reply.created_at,
            tool__in=[
                "run_planning_checks",
                "create_person",
                "create_music",
                "start_scene_agent",
                "draw_scene_picture",
                "film",
                "pass_note",
                "assemble_ad",
            ],
        ).exists()
    )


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
    (fix triage DW-bug-1)."""
    with transaction.atomic():
        session = Session.objects.select_for_update().get(pk=session_id)
        if session.deleted_at is not None or _filter_stop_waits_for_owner(session):
            return
        if session.producer_running and _a_copy_is_on_its_way(session):
            return
        session.producer_running = True
        session.producer_seen_at = timezone.now()
        session.save(update_fields=["producer_running", "producer_seen_at"])
        transaction.on_commit(lambda: run_producer.delay(session_id))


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


def another_session_is_busy(session: Session) -> bool:
    """Whether a session other than `session` is working, so `session` mustn't start.
    A producer marked running counts however long ago it was seen: one that died is
    always started again, so it works or soon will. Nothing starts a scene step again, so a
    running step only counts while its heartbeat is recent. Never, with ONE_AD_AT_A_TIME
    off, as for a run of several ads at once."""
    if not settings.ONE_AD_AT_A_TIME:
        return False
    others = Session.objects.filter(deleted_at__isnull=True).exclude(pk=session.pk)
    if others.filter(producer_running=True).exists():
        return True
    since = _step_dead_since()
    return (
        SceneStep.objects.filter(
            status=SceneStep.Status.RUNNING,
            seen_at__gt=since,
            tool_call__session__deleted_at__isnull=True,
        )
        .exclude(tool_call__session=session)
        .exists()
    ) or (
        page_video_watch.accepted_watches()
        .filter(
            status=PageVideoWatch.Status.RUNNING, seen_at__gt=since, product__session__isnull=False
        )
        .exclude(product__session=session)
        .exists()
    )


def _made_for_the_scene_before(number: int) -> str:
    """What the producer is told of a clip step's clip made for its scene as it was before a
    plan edit."""
    return (
        f"It was made for scene {number} as it was before the plan changed, so it is stale "
        f"and scene {number} isn't finished: make its stale steps again if the scene needs them."
    )


@dataclass(frozen=True)
class StepWork:
    """What one kind of scene step does: the work itself, what the producer is told when it
    finishes, and what the chat shows then."""

    # Gives what it made.
    make: Callable[[SceneStep], ProducedItem | None]
    finished: Callable[[SceneStep, ProducedItem | None], str | loop.ToolResult]
    shown: Callable[[SceneStep, ProducedItem | None], list[messages.AttachedFile]]
    pictures: Callable[[SceneStep, ProducedItem | None], Sequence[Image | Shown]] | None = None


def _retired_step(step: SceneStep) -> ProducedItem | None:
    """Old producer steps cannot submit work after their provider path was retired."""
    raise ClipFailed(
        "this producer scene step was retired; start its scene agent to make a new clip"
    )


RETIRED_STEP = StepWork(
    make=_retired_step,
    finished=lambda _step, _made: "",
    shown=lambda _step, _made: [],
)


STEP_WORK = {
    SceneStep.Kind.DRAW_SCENE_PICTURE: StepWork(
        make=one_agent_pictures.starting_picture_work,
        finished=one_agent_scenes.finished,
        shown=one_agent_scenes.shown,
        pictures=one_agent_scenes.pictures,
    ),
    SceneStep.Kind.END_SCENE_PICTURE: StepWork(
        make=one_agent_pictures.make_end,
        finished=one_agent_pictures.end_finished,
        shown=lambda _step, _picture: [],
    ),
    SceneStep.Kind.FILM_SCENE: StepWork(
        make=one_agent_filming.film,
        finished=one_agent_filming.finished,
        shown=lambda _step, _clip: [],
    ),
    SceneStep.Kind.SCENE_AGENT: StepWork(
        make=scene_agent.run,
        finished=scene_agent.finished,
        shown=lambda step, clip: (
            [
                messages.AttachedFile(
                    Attachment.Kind.VIDEO,
                    clip.file,
                    step.scene.number,
                    version_label(clip),
                    clip=clip,
                )
            ]
            if clip and step.agent_fix.passed_id == clip.pk
            else []
        ),
    ),
}


def _step_name(step: SceneStep, *, numbered_ads: bool = False) -> str:
    """Such as "scene 1's starting picture"."""
    prefix = f"ad {step.scene.job.number}, " if numbered_ads else ""
    return f"{prefix}scene {step.scene.number}'s {STEP_NAMES[SceneStep.Kind(step.kind)]}"


def _scene_agent_children() -> QuerySet[SceneStep]:
    """Render and Scribe checkpoints run inside their scene agent or film step.

    Early H3 workers could leave these children marked running. Their parent resumes
    the paid work; dispatching a child as a producer step would retire it by mistake.
    """
    return SceneStep.objects.filter(
        Q(tool_call__agent_fix__step__kind=SceneStep.Kind.SCENE_AGENT)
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
    if _scene_agent_children().filter(pk=step.pk).exists():
        SceneStep.objects.filter(pk=step.pk, status=SceneStep.Status.RUNNING).update(
            status=SceneStep.Status.FINISHED
        )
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
    step.taken_at = now
    session = step.tool_call.session
    work = STEP_WORK.get(SceneStep.Kind(step.kind), RETIRED_STEP)
    # Every failure sent to Sentry while it works names its scene and step.
    with monitoring.working_on(
        session=str(session.pk), ad=session.name, scene=step.scene.number, step=step.kind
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
                    and step.tool_call.model_calls.filter(
                        outcome=ModelCall.Outcome.STARTED
                    ).exists()
                ):
                    raise DrawRequestInterrupted
                made = work.make(step)
            # Again once the work has written the prompt its model was given.
            _asked(traced, step, prompt=_prompt_given(step))
            _finish(step, work, made, session, traced)
        tracing.flush()
    # Whatever stops the step, it isn't left running: the producer is told why.
    except Exception as error:
        refused = isinstance(error, loop.Refused) and step.kind in one_agent_scenes.MAKING_STEPS
        if not refused and not isinstance(error, EXPECTED_FAILURES):
            logger.exception("Scene step %s failed", step_id)
        tracing.flush()
        with transaction.atomic():
            if step.kind in (SceneStep.Kind.SCENE_AGENT, *one_agent_scenes.MAKING_STEPS):
                Job.objects.select_for_update().get(pk=step.scene.job_id)
            if not _still_running(step):
                return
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


def _finish(
    step: SceneStep,
    work: StepWork,
    made: ProducedItem | None,
    session: Session,
    traced: tracing.Traced,
) -> None:
    """Show what a scene step made and finish it, then tell whoever started it."""
    # Shown and finished together, so a step run again never shows anything twice. The
    # pending note is started only after that result has committed.
    with transaction.atomic():
        # The job, then the chat, as every writer of a plan locks them: a notice said
        # here locks the job after the chat's message, so the job is locked first.
        Job.objects.select_for_update().get(pk=step.scene.job_id)
        step.scene.refresh_from_db(fields=["number"])
        # Failed as dead while it worked, as when its heartbeat stopped for a while: the
        # producer was told then, and its scene may be made again, so it is left failed.
        if not _still_running(step):
            return
        shown = work.shown(step, made)
        if shown:
            posted = messages.add(
                session,
                role=Message.Role.AGENT,
                carrying=shown,
                step=step_signals.signal(step, Message.StepState.MADE),
            )
            if made is not None and made.kind == ProducedItem.Kind.STARTING_PICTURE:
                picture_progress.land(step.tool_call, posted)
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
        step.finished_at = timezone.now()
        step.save(update_fields=["status", "result", "pictures", "finished_at"])
        tracing.handed_back(traced, step.result)
        # Once its step is finished, so its tries are versions.
        if step.kind == SceneStep.Kind.CLIP and step.shows and agent_gave_up(step):
            say_the_agent_gave_up(step)
        # A photo or video the shop owner answered the fixing agent's question with as its
        # fix ended, before the fix took it: the step runs again for it.
        if step.kind in (SceneStep.Kind.CLIP, SceneStep.Kind.SCENE_AGENT):
            owner_answers.run_with_a_late_answer(step)
        # The producer wake commits with FINISHED so an interrupted dispatch can be resumed.
        pending_note = (
            step.kind == SceneStep.Kind.SCENE_AGENT
            and scene_agent.current_run(step.agent_fix).finished_at is None
        )
        if session.one_agent or (not pending_note and not _others_running(step)):
            wake_producer(str(session.pk))
    # A note's refused start must never roll back the clip and FINISHED above.
    from .scene_tools import start_pending_note

    if pending_note:
        start_pending_note(step)
        if not session.one_agent:
            with transaction.atomic():
                Job.objects.select_for_update().get(pk=step.scene.job_id)
                if not _others_running(step):
                    wake_producer(str(session.pk))


def _others_running(step: SceneStep) -> bool:
    """Whether a scene step of the step's ad other than it is still running."""
    return _running(step.scene.job_id).exclude(pk=step.pk).exists()


def _running(job_id: UUID) -> QuerySet[SceneStep]:
    """The scene steps of the ad `job_id` still running: the one wake rule (round 7, item 13)
    reads them both where a step finishes and where the producer stops."""
    return SceneStep.objects.filter(scene__job_id=job_id, status=SceneStep.Status.RUNNING)


def _still_running(step: SceneStep) -> bool:
    """Whether the step is still running, its row locked until the transaction ends, so it
    can't be failed as dead while it finishes, nor finished once it was."""
    running = SceneStep.objects.select_for_update().filter(
        pk=step.pk, status=SceneStep.Status.RUNNING
    )
    if step.kind in one_agent_scenes.MAKING_STEPS:
        running = running.filter(taken_at=step.taken_at)
    return running.exists()


def _told_it_ended(step: SceneStep) -> None:
    """Tell the producer, which started it, that a step failed or stopped: it is woken to read
    it."""
    wake_producer(str(step.tool_call.session_id))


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
    has_clip, scene_failure = (
        scene_agent.failed(step) if step.kind == SceneStep.Kind.SCENE_AGENT else (True, "")
    )
    recover = not has_clip and _after_go(step)
    step.result = f"Background step failed: {_step_name(step)} couldn't be made: {reason}"
    if has_clip:
        ways_on = _ended_partway_ways_on(step) if ended_partway else ""
        step.result += (
            f" {ways_on}{_kept_clips_ways_on(step)}Take a way on; tell the shop owner only if they "
            f"can help.{scene_failure}"
        )
    elif recover:
        step.result += (
            f"{scene_failure} Re-plan this shot and carry on without asking. Keep its length "
            "and use the next replacement step in Shot recovery."
        )
    else:
        step.result += (
            f"{scene_failure} Offer to film it again or remove it, and wait for the owner's choice."
        )
    if step.kind == SceneStep.Kind.FILM_SCENE:
        filmed = AgentFixTry.objects.filter(tool_call=step.tool_call).first()
        if filmed is not None:
            step.result += one_agent_filming.retry_notes(step, filmed, finding=True)
    if step.kind in one_agent_scenes.MAKING_STEPS and (run := step.tool_call.scene_run) is not None:
        step.result += one_agent_changes.result(run, step)
    step.save(update_fields=["status", "reason", "result", "finished_at"])
    if plainly is not None:
        step_signals.say_not_made(step, plainly, owner_can_help=owner_can_help and not recover)


def _kept_clips_ways_on(step: SceneStep) -> str:
    """For a clip step that kept its clip before it ended, with no fixing agent on it (as when
    the worker stopped while the judge looked at it): that it can be kept or made again, as a
    sentence to follow another. Blank otherwise."""
    if step.kind != SceneStep.Kind.CLIP or AgentFix.objects.filter(step=step).exists():
        return ""
    clip = step.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("id").first()
    if clip is None:
        return ""
    number = step.scene.number
    return (
        f"Its clip (version {clip.version}) was made before the step ended, but scene {number} "
        f"isn't finished with it: keep it with keep_try for scene {number}, try 0, or make a "
        "new one with start_scene_agent. "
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
    # Only a clip made for the scene as it stands can be kept: a stale one can't be assembled.
    current = stale.current_clip(Scene.objects.get(pk=step.scene_id))
    skip = (
        f"scene {number} keeps the clip it has"
        if current is not None
        else f"remove scene {number} with remove_scene, and the ad is made without it"
    )
    return f"Start it again with start_scene_agent for scene {number}, or skip it: {skip}. "


def _end_keeping_the_clip(step: SceneStep, reason: str) -> None:
    """End a clip step run again to carry its fix on (`carries_its_fix_on`), whose work
    stopped partway for `reason`: it had finished with its clip in the ad, and that clip, or
    the last try the fix filmed since, stays there, the step finished with it as a give-up
    leaves it. Never failed, so the scene keeps a clip and nothing is made again. Recorded in
    red."""
    number = step.scene.number
    kept = AgentFix.objects.select_related("kept").get(step=step).kept
    assert kept is not None, "a fix carried on had a clip in the ad, and its give-up keeps one"
    step.status = SceneStep.Status.FINISHED
    step.result = (
        f"Background step finished: scene {number}'s fix couldn't carry on: {reason} The clip "
        f"that was in the ad (version {kept.version}) stays in the ad, and scene {number} is "
        "finished with it, so nothing needs making again. Tell the shop owner the fix couldn't "
        "carry on."
    )
    step.finished_at = timezone.now()
    step.save(update_fields=["status", "result", "finished_at"])
    stopped = (
        " with your answer: its work stopped partway again after it was started again"
        if owner_answers.resuming(step)
        else ": its work stopped partway after it was carried on"
    )
    # For the developer (spec #272): the shop owner's ad is as it was. The scene's card is told
    # the step ended with its clip.
    ended = messages.StepSignal(
        number, Message.StepKind.CLIP, Message.StepState.MADE, ad=step.scene.job.number
    )
    post_notice(
        step.scene.job,
        notices.FIX_NOT_CARRIED_ON,
        f"Scene {number}'s fix couldn't carry on{stopped}, so the clip that was in the ad stays "
        "there.",
        Message.Level.PROBLEM,
        step=ended,
        scene=number,
    )
    messages.add(
        step.tool_call.session, role=Message.Role.NOTICE, level=Message.Level.INFO, step=ended
    )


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
    """Fail each of `steps` whose work stopped for `reason`, as the fixing agent's give-up
    leaves its scene, tell the chat, and `tell` whoever started it, together. Each on its
    own: one whose fixing can't be ended is still failed, with a red notice, so it never
    stays running; the rest are ended either way. Gives the steps failed."""
    stopped = []
    for step in steps:
        try:
            with transaction.atomic():
                if step.kind == SceneStep.Kind.SCENE_AGENT:
                    Job.objects.select_for_update().get(pk=step.scene.job_id)
                if not _still_running(step):
                    continue
                # A step run again with the shop owner's answer had finished, its clip in
                # the ad: it runs again from its checkpoints, failed only past the limit.
                if owner_answers.resuming(step) and owner_answers.run_again(step):
                    continue
                # Before the step ends, so its scene is as the fixing agent's give-up
                # leaves it.
                if step.kind not in (SceneStep.Kind.SCENE_AGENT, *one_agent_scenes.MAKING_STEPS):
                    end_the_agents_fixing(step)
                if carries_its_fix_on(step):
                    _end_keeping_the_clip(step, reason)
                else:
                    _fail(step, reason, "it was stopped partway.", ended_partway=True)
                if tell is not None:
                    tell(step)
        except Exception:
            logger.exception("Scene step %s couldn't be ended", step.pk)
            try:
                with transaction.atomic():
                    if step.kind == SceneStep.Kind.SCENE_AGENT:
                        Job.objects.select_for_update().get(pk=step.scene.job_id)
                    if not _still_running(step):
                        continue
                    _fail(step, reason, "it was stopped partway.", ended_partway=True)
                    post_notice(
                        step.scene.job,
                        notices.STEP_NOT_WRAPPED_UP,
                        f"{_step_name(step).capitalize()} stopped partway, and the fixing "
                        "agent's tries on it couldn't be wrapped up. Make it again.",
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
def fail_dead_steps() -> None:
    """Fail every scene step whose worker was killed: one taken, whose heartbeat hasn't been
    seen for STEP_FAILED_AFTER_SECONDS. Nothing else ever ends it, and while it runs its
    scene can't be made again (round 6). Its producer is told, as for any failed step, in
    the same transaction. Run every minute."""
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
    page_video_watch.recover()


def carry_on_after_the_worker_starts() -> None:
    """Deal with whatever the worker was doing when it stopped. There is one worker, so as
    it starts nothing from before can still be running. Checkpointed scene steps resume;
    any remaining steps fail and their producer is told. Each producer that should be working starts
    straight away rather than once its heartbeat has been missed, unless another session
    started while the worker was down."""
    page_video_watch.recover(worker_started=True)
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
        resumable_kinds = (SceneStep.Kind.SCENE_AGENT, *one_agent_scenes.MAKING_STEPS)
        resumable = running.filter(kind__in=resumable_kinds)
        for step_id, kind, taken_at in resumable.values_list("pk", "kind", "taken_at"):
            if kind in one_agent_scenes.MAKING_STEPS and taken_at is not None:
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
            # Not seen since the worker stopped, so wake_producer starts it again, and no
            # copy from before holds it.
            Session.objects.filter(pk=session.pk).update(producer_seen_at=None, **LET_GO)
            wake_producer(str(session.pk))
    product_card.resume_interrupted()


@worker_ready.connect
def _when_the_worker_starts(**_: object) -> None:
    carry_on_after_the_worker_starts()
    connection.close()
