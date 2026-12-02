"""The producer's doors into the scene agent; expanded beside today's B-roll path."""

import logging
import re
from typing import Any

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field

from agents import asked_changes
from agents.loop import Refused
from agents.models import AskedChangeFiling, SystemNote, ToolCall
from agents.owner_quotes import QuoteNotFound, check_quotes, check_session_quotes
from agents.producer_common import AdTool, _a_checked_scene, _the_ad
from chat.models import Message, Session
from jobs import notices, work
from jobs.models import (
    PICTURE_PLAN_CHOICES,
    Job,
    OwnerQuestion,
    ProducedItem,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.pace import h3_clip_seconds
from jobs.scene_paths import is_silent

logger = logging.getLogger(__name__)


class StartSceneAgent(AdTool):
    """Start one filmed scene's agent in the background, with the producer's instruction.
    A spoken line must fit a clip. A scene that shows the ad's saved person needs their picture.
    Use the words page for text-only scenes.
    """

    name = "start_scene_agent"
    scene: int
    instruction: str = Field(description="What this scene must do, from the producer.")

    quotes: list[str] = Field(
        min_length=1, description="Exact chunks of the owner's own messages for this scene."
    )

    def run(self, call: ToolCall, *, owner_asked: bool = False) -> str:
        from . import producer
        from .tasks import failed_approaches

        try:
            check_session_quotes(call.session, self.quotes, through=call.read_up_to)
        except QuoteNotFound as error:
            raise Refused(str(error)) from error
        scene = _a_checked_scene(call, self.scene, ad=self.ad)
        if not self.instruction.strip():
            raise Refused("say what this scene must do in the producer's instruction.")
        with transaction.atomic():
            if call.tool != "pass_note":
                Job.objects.select_for_update().get(pk=scene.job_id)
                current = _a_checked_scene(call, self.scene, ad=self.ad)
                if current.pk != scene.pk:
                    raise Refused(
                        f"scene {self.scene} changed in the plan while this step was starting. "
                        "Read the current plan and start the scene still needed."
                    )
                scene = current
                asked_changes.require_producer_start(call, scene)
            running = scene.steps.filter(status=SceneStep.Status.RUNNING).first()
            if running is not None:
                if running.kind == SceneStep.Kind.SCENE_AGENT:
                    raise Refused(f"scene {scene.number}'s agent is already working.")
                step_name = producer.STEP_NAMES[SceneStep.Kind(running.kind)]
                raise Refused(f"scene {scene.number}'s {step_name} is still being made.")
            prior_block = call.scene_steps.filter(
                scene=scene, status=SceneStep.Status.FAILED
            ).first()
            if prior_block is not None:
                raise Refused(prior_block.reason)
            failed = [] if owner_asked else failed_approaches(scene)
            if len(failed) >= 3:
                raise Refused("both replacements failed. Keep the shot on the words page.")
            if any(_same_approach(step, scene) for step in failed):
                raise Refused("change how you plan to film this shot with edit_scene first.")
            blocker = _filming_blocker(scene)
            if blocker:
                if failed:
                    if Session.objects.select_for_update().get(pk=call.session_id).paused_at:
                        raise Refused(producer.loop.PAUSED)
                    _record_blocked_approach(call, scene, self.instruction.strip(), blocker)
            else:
                producer._start_step(
                    call,
                    scene,
                    SceneStep.Kind.SCENE_AGENT,
                    busy=f"scene {scene.number}'s agent is already working.",
                    note=self.instruction.strip(),
                )
        if blocker:
            raise Refused(blocker)
        return (
            f"Started scene {scene.number}'s agent in the background; "
            "you will be told how it ended."
        )


def _same_approach(step: SceneStep, scene: Scene) -> bool:
    def words(action: str) -> list[str]:
        return re.findall(r"\w+", action.casefold())

    return (
        words(step.shows) == words(scene.shows)
        and all(
            step.plan_choices.get(field) == getattr(scene, field)
            for field in (*PICTURE_PLAN_CHOICES, "sound")
        )
        and step.scene_pictures == scene.scene_pictures
        and step.piece == scene.piece
        and step.excluded == scene.excluded
        and step.place_id == scene.place_id
    )


def _filming_blocker(scene: Scene) -> str:
    silent = is_silent(scene)
    speaks = scene.sound != "music" if scene.sound else not silent
    if speaks:
        try:
            h3_clip_seconds(len(scene.line.split()))
        except ValueError as error:
            return f"Scene {scene.number} cannot be filmed in one clip. {error} Shorten it first."
    needs_person = (
        scene.saved_person_in_shot if scene.saved_person_in_shot is not None else not silent
    )
    if needs_person and work.latest(scene.job, ProducedItem.Kind.PORTRAIT) is None:
        return "the presenter hasn't been made yet. Create the person before trying this shot."
    return ""


def _record_blocked_approach(call: ToolCall, scene: Scene, note: str, reason: str) -> None:
    from .scene_agent import NO_USABLE_CLIP

    ended = timezone.now()
    SceneStep.objects.create(
        scene=scene,
        tool_call=call,
        kind=SceneStep.Kind.SCENE_AGENT,
        status=SceneStep.Status.FAILED,
        finished_at=ended,
        producer_read_at=ended,
        reason=reason,
        result=f"{reason} {NO_USABLE_CLIP}",
        note=note,
        **SceneStep.snapshot(scene),
    )
    notices.post_notice(
        scene.job,
        notices.SCENE_RECOVERY_BLOCKED,
        f"Scene {scene.number}'s replacement could not start: {reason}",
        Message.Level.PROBLEM,
        scene=scene.number,
    )


class SceneNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    instruction: str = Field(min_length=1)
    quotes: list[str] = Field(min_length=1)
    asked_change: int | None = Field(
        default=None, description="Number of the asked change on file, if it is the same result."
    )
    new_asked_change: str | None = Field(
        default=None, description="One plain sentence saying what new result the owner asked for."
    )
    owner_asked: bool = Field(
        default=False,
        description="True only when the shop owner asked for this change. Leave it false "
        "for your own re-plan while making the first ad or when the owner says to finish "
        "with what there is.",
    )


class PassNote(AdTool):
    """Pass a separate instruction and checked owner quotes to each scene, even while busy.
    A note opens a fresh run in the scene's existing conversation."""

    name = "pass_note"
    scenes: list[SceneNote] = Field(min_length=1)

    def run(self, call: ToolCall) -> str:
        from . import producer

        if len({note.scene for note in self.scenes}) != len(self.scenes):
            raise Refused("name each scene once, with all its instruction and quotes.")
        said = []
        related_changes: set[int] = set()
        job = _the_ad(call, self.ad)
        several_ads = job is not None and call.session.jobs.exclude(pk=job.pk).exists()
        with transaction.atomic():
            # Serialize every scene's window against the worker's finished-step handling.
            if job is not None:
                Job.objects.select_for_update().get(pk=job.pk)
            for note in self.scenes:
                filing = None
                try:
                    # A refused scene rolls back only its own handoff.
                    with transaction.atomic():
                        if not note.instruction.strip():
                            raise Refused("say what this scene must do in the instruction.")
                        scene = _a_checked_scene(call, note.scene, ad=self.ad)
                        earlier = (
                            asked_changes.filed_already(call, scene) if note.owner_asked else ""
                        )
                        if earlier:
                            said.append(earlier)
                            continue
                        if SceneAgentRun.objects.filter(
                            agent_fix__step__scene=scene,
                            quotes__contains=[{"handed_by": call.pk}],
                        ).exists():
                            said.append(f"Scene {scene.number}'s note was handed on already.")
                            continue
                        try:
                            if several_ads:
                                owner_messages = call.session.messages.filter(
                                    created_at__lte=call.created_at
                                )
                                if call.read_up_to is not None:
                                    owner_messages = owner_messages.filter(seq__lte=call.read_up_to)
                                verified = check_quotes(
                                    owner_messages.order_by("-seq"), note.quotes
                                )
                            else:
                                verified = check_session_quotes(
                                    call.session, note.quotes, through=call.read_up_to
                                )
                        except QuoteNotFound as error:
                            raise Refused(
                                f"the quote {error.quote!r} wasn't found in the owner's "
                                "messages; quote it exactly."
                            ) from error
                        quotes = [
                            {
                                "text": quote.text,
                                "message_id": quote.message.pk,
                                "handed_by": call.pk,
                                "owner_asked": note.owner_asked,
                            }
                            for quote in verified
                        ]
                        if note.owner_asked:
                            filing = asked_changes.file_note(
                                call,
                                scene,
                                asked_change=note.asked_change,
                                new_asked_change=note.new_asked_change,
                                instruction=note.instruction.strip(),
                            )
                            if filing.refusal:
                                said.append(filing.refusal)
                                continue
                        else:
                            asked_changes.require_producer_start(call, scene)
                        question = OwnerQuestion.objects.filter(
                            scene=scene, answered_at__isnull=True, answer__isnull=True
                        ).first()
                        if question is not None:
                            answer = producer._hand_the_answer_back(
                                call,
                                scene,
                                question,
                                note.instruction,
                                checked_quotes=quotes,
                                several_ads=several_ads,
                                asked_filing=filing,
                            )
                            if answer is not None:
                                answer_run = filing.runs.order_by("pk").last() if filing else None
                                said.append(answer + asked_changes.filed_line(filing, answer_run))
                                continue
                        opened = open_note(call, note, scene, quotes, asked_filing=filing)
                        if isinstance(opened, str):
                            said.append(asked_changes.note_could_not_start(filing, opened))
                            continue
                        answer = (
                            f"Scene {scene.number}'s note opens a new run in its same chat; "
                            "you will be told how it ends."
                        )
                        previous = opened.agent_fix.scene_runs.filter(
                            number=opened.number - 1, reason=SceneAgentRun.SUPERSEDED
                        ).first()
                        if previous is not None and previous.asked_filing is not None:
                            related_changes.add(previous.asked_filing.coverage.change_id)
                        said.append(
                            answer
                            + asked_changes.filed_line(filing, opened)
                            + asked_changes.run_ended(
                                opened.agent_fix.step, previous, include_linked=False
                            )
                        )
                except Refused as error:
                    answer = f"Scene {note.scene}'s note was refused: {error}"
                    if isinstance(error, asked_changes.BriefBeforeRepeat):
                        asked_changes.record_repeat_brief(error, answer)
                    if isinstance(error, asked_changes.AskedChangeRefused):
                        related_changes.add(error.change_id)
                    if filing is not None:
                        related_changes.add(filing.coverage.change_id)
                    said.append(answer)
            said.extend(asked_changes.linked_filing_lines(call, related_changes))
        return "\n".join(said)


def open_note(
    call: ToolCall,
    note: SceneNote,
    scene: Scene,
    quotes: list[dict[str, Any]],
    *,
    asked_filing: AskedChangeFiling | None = None,
) -> SceneAgentRun | str:
    """Open the normal note window; historical question answers use the same entry."""
    from . import scene_agent
    from .scene_agent.change_scene import SNAPSHOT

    step = scene.steps.filter(
        kind=SceneStep.Kind.SCENE_AGENT, status=SceneStep.Status.RUNNING
    ).first()
    if step is None:
        return _start_idle_note(call, note, scene, quotes, asked_filing=asked_filing)
    fixing = scene_agent.started(step)
    window = scene_agent.current_run(fixing)
    if window.finished_at is None:
        window.finished_at = timezone.now()
        window.reason = SceneAgentRun.SUPERSEDED
        window.save(update_fields=["finished_at", "reason"])
    snapshot = {field: getattr(scene, field) for field in SNAPSHOT}
    opened = SceneAgentRun.objects.create(
        agent_fix=fixing,
        number=window.number + 1,
        instruction=note.instruction.strip(),
        quotes=quotes,
        scene_before=snapshot,
        asked_filing=asked_filing,
    )
    fixing.scene_before = snapshot
    fixing.save(update_fields=["scene_before"])
    return opened


def _start_idle_note(
    call: ToolCall,
    note: SceneNote,
    scene: Scene,
    quotes: list[dict[str, Any]],
    *,
    asked_filing: AskedChangeFiling | None = None,
) -> SceneAgentRun | str:
    from . import scene_agent

    try:
        answer = StartSceneAgent(
            scene=scene.number, instruction=note.instruction, quotes=note.quotes
        ).run(call, owner_asked=asked_filing is not None)
    except Refused as error:
        return f"Scene {scene.number}'s note couldn't start: {error}"
    step = call.scene_steps.filter(
        scene=scene,
        kind=SceneStep.Kind.SCENE_AGENT,
        status=SceneStep.Status.RUNNING,
    ).first()
    if step is None:
        return answer
    fixing = scene_agent.started(step)
    window = scene_agent.current_run(fixing)
    window.quotes = quotes
    window.asked_filing = asked_filing
    window.save(update_fields=["quotes", "asked_filing"])
    return window


def start_pending_note(step: SceneStep) -> bool:
    """After its finish commits, start the late note or tell the producer to pass it again."""
    from . import scene_agent

    if step.kind != SceneStep.Kind.SCENE_AGENT:
        return False
    with transaction.atomic():
        Job.objects.select_for_update().get(pk=step.scene.job_id)
        # An edit can move this scene after the worker loaded its step, even between
        # committing the clip and starting the pending note.
        step.scene = Scene.with_removed.get(pk=step.scene_id)
        fixing = step.agent_fix
        pending = scene_agent.current_run(fixing)
        if (
            fixing.finished_at is None
            or pending.finished_at is not None
            or pending.created_at <= fixing.finished_at
        ):
            return False
        opened: SceneAgentRun | str
        try:
            with transaction.atomic():
                call = ToolCall.objects.get(pk=pending.quotes[0]["handed_by"])
                if step.scene.removed_at is not None:
                    opened = (
                        f"Scene {step.scene.number}'s note couldn't start: the scene was removed."
                    )
                else:
                    opened = _start_idle_note(
                        call,
                        SceneNote(
                            scene=step.scene.number,
                            instruction=pending.instruction,
                            quotes=[quote["text"] for quote in pending.quotes],
                        ),
                        step.scene,
                        pending.quotes,
                        asked_filing=pending.asked_filing,
                    )
        except Exception as error:
            logger.exception("Pending note for scene %s couldn't start", step.scene.number)
            opened = f"Scene {step.scene.number}'s note couldn't start: {error}"
            notices.post_notice(
                step.scene.job, notices.PENDING_NOTE_FAILED, opened, Message.Level.PROBLEM
            )
        if isinstance(opened, str):
            # The completed clip is already committed. Keep this note's exact words
            # in its run and a separate producer note, including how to retry. A
            # producer turn may already have read the completed step's result.
            pending.reason = (
                f"{opened} "
                f"Instruction: {pending.instruction} "
                f"Owner quotes: {[quote['text'] for quote in pending.quotes]}. "
                "Resolve the reason or choose a workable scene, then pass it again with "
                "pass_note yourself. Respect the owner’s pause and ask for agreement before "
                "changing the voice or refilming an old version. "
                "otherwise continue without waiting for another owner message."
            )
            pending.step_failed = True
            SystemNote.objects.create(
                session=step.tool_call.session,
                kind=SystemNote.Kind.NOTE_WAITING,
                text=pending.reason + asked_changes.run_ended(step, pending),
            )
        else:
            pending.reason = scene_agent.PENDING_NOTE_DELIVERED
        pending.finished_at = timezone.now()
        pending.save(update_fields=["finished_at", "reason", "step_failed"])
        return True


def forward_change(call: ToolCall, scene: Scene, instruction: str) -> str:
    """Hand a producer change to the busy scene through its normal pending-note window."""
    with transaction.atomic():
        Job.objects.select_for_update().get(pk=scene.job_id)
        if not scene.steps.filter(
            kind=SceneStep.Kind.SCENE_AGENT, status=SceneStep.Status.RUNNING
        ).exists():
            return ""
        if SceneAgentRun.objects.filter(
            agent_fix__step__scene=scene, quotes__contains=[{"handed_by": call.pk}]
        ).exists():
            return ""
        locked = Session.objects.select_for_update().get(pk=call.session_id)
        through = locked.producer_read_up_to
        if call.read_up_to is not None:
            through = min(through, call.read_up_to)
        source = (
            locked.messages.filter(role=Message.Role.USER, pasted_page=False, seq__lte=through)
            .filter(created_at__lte=call.created_at)
            .exclude(text="")
            .order_by("-seq")
            .first()
        )
        if source is None:
            return ""
        scene.refresh_from_db()
        opened = open_note(
            call,
            SceneNote(scene=scene.number, instruction=instruction, quotes=[source.text]),
            scene,
            [
                {
                    "text": source.text,
                    "message_id": source.pk,
                    "handed_by": call.pk,
                    "owner_asked": False,
                }
            ],
        )
        if isinstance(opened, str):
            return opened
        return f"The {instruction} change was passed to scene {scene.number}'s busy agent."
