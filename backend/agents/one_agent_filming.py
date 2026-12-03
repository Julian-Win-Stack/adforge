"""Film and choose the Producer's own scene clips."""

from django.db import transaction
from django.db.models import QuerySet
from pydantic import Field, StrictInt

from adforge import file_store
from chat import messages
from chat.models import Attachment, Message
from gateway.call_observer import NOT_SUBMITTED
from gateway.models import ModelCall
from gateway.types import RefusedForMoney
from jobs import colours, cut_and_send, library, notices, pace, scene_pictures, script_words, work
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.picture_rules import SIDE_RULE
from jobs.scene_look import with_ad_look

from . import execution_boundary, one_agent_scenes, scene_agent, step_signals
from .loop import Refused, ToolResult
from .models import ToolCall
from .producer_common import AdTool
from .scene_agent import lifecycle
from .scene_agent.film import judge_picture_references, render_try, submit_try
from .scene_agent.keep_clip import KeepClip, _keep, _tries
from .scene_agent.reference import pieces_for
from .scene_forms import prose_video_prompt


def submitted_films() -> QuerySet[ModelCall]:
    """The saved receipts from which the worker can recover an already paid clip."""
    return ModelCall.objects.filter(
        purpose="make_broll_clip", outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="video_id"
    )


_FILM_RETRY_CLAIM = {"film_retry_claimed": True}


def _claim_unbilled_film_retry(call: ToolCall) -> bool:
    """Use the latest proof of no charge once, before retrying a provider request."""
    attempts = list(
        ModelCall.objects.filter(tool_call=call, purpose="make_broll_clip")
        .only("outcome", "error", "cost_usd", "video_seconds", "output")
        .order_by("pk")
    )
    if not attempts or any(
        attempt.outcome != ModelCall.Outcome.FAILED
        or attempt.cost_usd
        or attempt.video_seconds
        or not attempt.error.startswith((f"{RefusedForMoney.__name__}:", NOT_SUBMITTED))
        or attempt.output not in (None, _FILM_RETRY_CLAIM)
        for attempt in attempts
    ):
        return False
    # A worker that loses the retry's receipt has no new proof to claim safely.
    return (
        ModelCall.objects.filter(pk=attempts[-1].pk, output__isnull=True).update(
            output=_FILM_RETRY_CLAIM
        )
        == 1
    )


class FilmScene(AdTool):
    __doc__ = (
        "Film from the scene's starting picture in the background. Describe what happens "
        "from the first frame to the last. Code adds the reference, product lock and the "
        "scene's speech or no-speech instructions. Start independent films in one turn. "
        f"You'll see the frames, checks and words heard as each clip finishes. {SIDE_RULE}"
    )

    name = "film"
    scene: int
    description: str = Field(description="The visible action and camera in your own words.")
    sounds: str = Field(description="The quiet sounds in the scene, apart from any speech.")
    picture: int | None = Field(
        default=None,
        description="Starting picture number from this scene. Null uses the last draw.",
    )
    seconds: StrictInt | None = Field(
        default=None,
        description="Source clip length, 5 to 15 whole seconds. Null uses the planned length.",
    )

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            if not call.scene_steps.filter(kind=SceneStep.Kind.FILM_SCENE).exists():
                scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
                one_agent_scenes.require_idle_scene(scene)
                run = one_agent_scenes.open_run(scene)
                if run is not None and lifecycle.clips_used_up(run):
                    raise Refused(lifecycle.CLIP_LIMIT_REACHED)
                self.clip_seconds(scene)
                picture = self.starting_picture(scene)
                one_agent_scenes.start_making_step(
                    call,
                    scene,
                    SceneStep.Kind.FILM_SCENE,
                    run=run,
                    note=self.description,
                    picture=picture,
                )
                scene.plan_again()
        return f"Started filming scene {self.scene}. You'll see the clip when it is ready."

    def clip_seconds(self, scene: Scene) -> int:
        seconds = self.seconds
        limits = f"{pace.SHORTEST_CLIP_SECONDS} to {pace.LONGEST_CLIP_SECONDS} whole seconds"
        if seconds is None:
            if scene.seconds is None:
                raise Refused(f"Give the clip a length of {limits}.")
            if not 0 < scene.seconds <= pace.LONGEST_CLIP_SECONDS:
                raise Refused(f"Set seconds to {limits} or change the planned length.")
            seconds = pace.h3_planned_clip_seconds(scene.seconds)
        if not pace.SHORTEST_CLIP_SECONDS <= seconds <= pace.LONGEST_CLIP_SECONDS:
            raise Refused(f"Set seconds to {limits}.")
        count = len(scene.line.split())
        if count:
            if problem := pace.h3_line_problem(count):
                raise Refused(f"{problem} Shorten the line or split it across scenes.")
            if problem := pace.h3_line_problem(
                count, cut_seconds=min(seconds, pace.h3_clip_seconds(count))
            ):
                raise Refused(f"{problem} Give the clip more seconds, shorten or split the line.")
        return seconds

    def starting_picture(self, scene: Scene) -> ProducedItem:
        pictures = scene.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, step__status=SceneStep.Status.FINISHED
        ).exclude(file="")
        if self.picture is not None:
            picture = pictures.filter(pk=self.picture).first()
            if picture is None:
                raise Refused("Name a finished starting picture from this scene.")
        else:
            picture = pictures.order_by("-created_at", "-pk").first()
            if picture is None:
                raise Refused("Draw a starting picture for this scene before filming.")
        if not scene_pictures.matches(picture, scene):
            raise Refused("The starting picture is out of date. Draw a new one before filming.")
        return picture


def film(step: SceneStep) -> ProducedItem:
    call = step.tool_call
    run = call.scene_run
    assert run is not None and step.picture is not None
    fixing = run.agent_fix
    row = fixing.tries.filter(tool_call=call).first()
    if row is None:
        scene, picture = step.scene, step.picture
        tool = FilmScene.model_validate(call.arguments)
        voice = work.voice_words(scene.job) if scene.line else ""
        prompt = prose_video_prompt(
            tool.description,
            tool.sounds,
            line=scene.line,
            on_camera=scene.sound == "speaking",
            voice_words=voice,
            gender=scene.job.person_gender,
        )
        prompt = with_ad_look(scene.job, prompt)
        execution_boundary.before_film(call, fixing, picture, None)
        colour = cut_and_send.planned_colour(scene)
        pieces = pieces_for(scene)
        sent = library.SentList(
            colour=colour or colours.NONE,
            pictures=[],
            pieces=pieces,
            left_out=[],
            recolours=[],
            prompt=prompt,
            mode="reference" if pieces else "start_frame",
            starting_picture=library.StartingPicture(file=picture.file),
            scene_run=run.pk,
            voice_words=voice,
            seconds=tool.clip_seconds(scene),
            picture_photos=judge_picture_references(scene, picture, colour),
        )
        row = submit_try(fixing, call, run, picture, prompt, sent, background_step=step)
    elif row.clip_id is None and not submitted_films().filter(tool_call_id=call.pk).exists():
        assert row.step is not None
        collected = work.collected_clip_file(row.step)
        if (not collected or not file_store.exists(collected)) and not _claim_unbilled_film_retry(
            call
        ):
            raise Refused(
                "The video request was interrupted before its receipt was saved. "
                "It may have been billed. Repeat the request only if the owner asks for a new clip."
            )
    render_try(fixing, row, transcribe=bool(step.line), background_step=step)
    assert row.clip is not None
    return row.clip


def finished(step: SceneStep, clip: ProducedItem | None) -> ToolResult:
    assert clip is not None and step.tool_call.scene_run is not None
    # The raw clip is visible on the card. The chat shows the clip when it is chosen.
    messages.add(
        step.tool_call.session,
        role=Message.Role.NOTICE,
        step=step_signals.signal(step, Message.StepState.MADE),
    )
    result = lifecycle._told(clip.agent_try, step.tool_call.scene_run)
    words = ""
    if step.line:
        transcript = work.clip_transcript(clip)
        if transcript is None:
            words = "\nThe spoken words could not be read back."
        else:
            heard = transcript.text
            match = script_words.tidy(heard) == script_words.tidy(step.line)
            finding = (
                "They match the planned line." if match else "They differ from the planned line."
            )
            words = f"\nWords heard: {heard!r}. {finding}"
    return ToolResult(f"Scene {step.scene.number}. {result.text}{words}", result.pictures)


def _ready_run(scene: Scene) -> SceneAgentRun:
    one_agent_scenes.require_idle_scene(scene)
    run = one_agent_scenes.open_run(scene)
    if run is None:
        raise Refused(f"Scene {scene.number} has no open run to finish.")
    return run


class KeepSceneClip(AdTool, KeepClip):
    """Finish this scene's run with a filmed try. Use the judge's advice and your own check."""

    scene: int
    try_number: int = Field(alias="try", ge=1, description="Try number from this scene's run.")

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
            run = _ready_run(scene)
            filmed = _tries(run).filter(number=self.try_number, clip__isnull=False).first()
            if filmed is None or filmed.clip is None:
                raise Refused("Choose a filmed try from this scene's run.")
            words = self.still_wrong.strip()
            note = self._clean_note(filmed.clip, words)
            if words and self.clean_seconds is None:
                raise Refused("Give the clean seconds when keeping a clip with findings.")
            _keep(run.agent_fix, run, filmed.clip, snapshot=filmed.scene_row, still_wrong=words)
            kept = run.agent_fix.kept
            assert kept is not None
            messages.add(
                call.session,
                role=Message.Role.AGENT,
                carrying=[
                    messages.AttachedFile(
                        Attachment.Kind.VIDEO,
                        kept.file,
                        scene.number,
                        work.version_label(kept),
                        clip=kept,
                    )
                ],
                step=messages.StepSignal(
                    scene.number, Message.StepKind.CLIP, Message.StepState.MADE, ad=scene.job.number
                ),
            )
            return scene_agent.checkpoint_ending(
                call, run, f"Kept try {self.try_number} for scene {scene.number}.\n{note}"
            )


class GiveUpScene(AdTool):
    """End this scene's run without keeping a new clip. Say what happened and what you'll do."""

    name = "give_up"
    scene: int
    reason: str = Field(description="Why the scene's clip could not be made.")
    alternative: str = Field(description="What you will do instead.")

    def run(self, call: ToolCall) -> str:
        reason, alternative = self.reason.strip(), self.alternative.strip()
        if not reason or not alternative:
            raise Refused("Say why the scene could not be made and what you will do instead.")
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
            run = _ready_run(scene)
            explanation = f"{reason} Alternative: {alternative}"
            kept = scene_agent.abandon_run(run.agent_fix, run, explanation)
            if not kept:
                notices.post_notice(
                    scene.job,
                    notices.SCENE_WITHOUT_CLIP,
                    f"Scene {scene.number}'s run ended without a new clip. {explanation}",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
            return scene_agent.checkpoint_ending(
                call, run, f"Scene {scene.number}'s run ended without a new clip. {explanation}"
            )
