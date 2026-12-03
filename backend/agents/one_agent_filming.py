"""Film and choose the Producer's own scene clips."""

from django.db import transaction
from django.db.models import QuerySet
from pydantic import Field, StrictInt

from chat import messages
from chat.models import Attachment, Message
from gateway.models import ModelCall
from jobs import colours, cut_and_send, library, notices, pace, script_words, work
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.picture_rules import SIDE_RULE

from . import (
    execution_boundary,
    one_agent_pictures,
    one_agent_scenes,
    reusable_media,
    scene_agent,
    step_signals,
)
from .loop import Refused, ToolResult
from .models import ToolCall
from .producer_common import AdTool
from .scene_agent import lifecycle
from .scene_agent.film import judge_picture_references, render_try, submit_try
from .scene_agent.keep_clip import KeepClip, _keep, _tries
from .scene_agent.reference import pieces_for
from .scene_forms import PULL_BACK, SilentMove, prose_video_prompt


def submitted_films() -> QuerySet[ModelCall]:
    """The saved receipts from which the worker can recover an already paid clip."""
    return ModelCall.objects.filter(
        purpose="make_broll_clip", outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="video_id"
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
        description="Starting picture number in this chat. Null uses this scene's last draw.",
    )
    seconds: StrictInt | None = Field(
        default=None,
        description="Source clip length, 5 to 15 whole seconds. Null uses the planned length.",
    )
    end_picture: int | None = Field(
        default=None, description="End picture number made from this starting picture, if needed."
    )
    move: SilentMove = Field(
        default="action", description="Use a previewed frame for a push in or pull back."
    )
    close_frame: int | None = Field(
        default=None,
        description="Close frame number from show_close_frame when moving to or from a crop.",
    )

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            step = call.scene_steps.filter(kind=SceneStep.Kind.FILM_SCENE).first()
            if step is None:
                scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
                one_agent_scenes.require_idle_scene(scene)
                run = one_agent_scenes.open_run(scene)
                if run is not None and lifecycle.clips_used_up(run):
                    raise Refused(lifecycle.CLIP_LIMIT_REACHED)
                self.clip_seconds(scene)
                picture = self.starting_picture(scene)
                _, _, end = self.frames(call, picture)
                reusable_media.check_ancestry(scene, [picture.file, *([end.file] if end else [])])
                source = None
                if picture.scene_id != scene.pk:
                    source = picture
                    reusable_media.check_picture_presenter(scene, source)
                    picture = reusable_media.use_picture(call, scene, source)
                step = one_agent_scenes.start_making_step(
                    call,
                    scene,
                    SceneStep.Kind.FILM_SCENE,
                    run=run,
                    note=self.description,
                    picture=picture,
                    made_from=source,
                )
                scene.plan_again()
        answer = f"Started filming scene {self.scene}. You'll see the clip when it is ready."
        if step.made_from is None:
            return answer
        caution = reusable_media.failed_picture_notes([step.made_from])
        return (
            f"{answer} Reusing starting picture {step.made_from_id} as starting picture "
            f"{step.picture_id} for scene {self.scene}." + (f" {caution}" if caution else "")
        )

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
        if self.picture is not None:
            picture = reusable_media.starting_picture(scene, self.picture)
            if picture.scene_id != scene.pk:
                return picture
        return one_agent_scenes.starting_picture(scene, self.picture)

    def frames(
        self, call: ToolCall, picture: ProducedItem
    ) -> tuple[str, str | None, ProducedItem | None]:
        if self.move != "action":
            if self.end_picture is not None:
                raise Refused(
                    "Use a camera move with a previewed crop or an end picture, one at a time."
                )
            if self.close_frame is None:
                raise Refused("Use show_close_frame and give its close frame number for this move.")
            close = one_agent_pictures.previewed_frame(call, picture, self.close_frame)
            if self.move == PULL_BACK:
                return close, picture.file, None
            return picture.file, close, None
        if self.close_frame is not None:
            raise Refused("Choose push in or pull back to film with a close frame.")
        if self.end_picture is None:
            return picture.file, None, None
        scene_id = picture.scene_id
        assert scene_id is not None
        end = (
            ProducedItem.objects.filter(
                pk=self.end_picture,
                kind=ProducedItem.Kind.END_PICTURE,
                made_from=picture,
                scene_id=scene_id,
                step__status=SceneStep.Status.FINISHED,
            )
            .exclude(file="")
            .first()
        )
        if end is None:
            raise Refused(
                "Choose an end picture made from this starting picture, or make one first."
            )
        return picture.file, end.file, end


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
        frame_picture = step.made_from or picture
        first, last, end = tool.frames(call, frame_picture)
        prompt = prose_video_prompt(
            tool.description,
            tool.sounds,
            line=scene.line,
            on_camera=scene.sound == "speaking",
            voice_words=voice,
            gender=scene.job.person_gender,
            has_end=last is not None,
        )
        execution_boundary.before_film(call, fixing, picture, end)
        colour = cut_and_send.planned_colour(scene)
        # H3's example-video request cannot pin first and last frames.
        pieces = pieces_for(scene) if last is None else []
        sent = library.SentList(
            colour=colour or colours.NONE,
            pictures=[],
            pieces=pieces,
            left_out=[],
            recolours=[],
            prompt=prompt,
            mode="reference" if pieces else "start_frame",
            starting_picture=library.StartingPicture(file=first),
            end_picture=library.StartingPicture(file=last) if last else None,
            keep_final_frame=last is not None,
            failed_end_picture_id=(
                end.pk if end and (end.ruling or {}).get("status") == "failed" else None
            ),
            scene_run=run.pk,
            voice_words=voice,
            seconds=tool.clip_seconds(scene),
            picture_photos=judge_picture_references(scene, frame_picture, colour),
        )
        row = submit_try(fixing, call, run, picture, prompt, sent, background_step=step)
    elif row.clip_id is None and not submitted_films().filter(tool_call_id=call.pk).exists():
        raise Refused(
            "The video request was interrupted before its receipt was saved. It may have been "
            "billed. Repeat the request only if the owner asks for a new clip."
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


class ReuseSceneClip(AdTool):
    """Keep another scene's saved clip for this scene. Use its number from the note.
    Use set_cut_windows to choose the part that plays here.
    """

    name = "reuse_clip"
    scene: int
    clip: int = Field(description="The number of a kept clip in this chat.")

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            reused = ProducedItem.objects.filter(
                step__tool_call=call, kind=ProducedItem.Kind.CLIP
            ).first()
            if reused is None:
                scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
                one_agent_scenes.require_idle_scene(scene)
                source = reusable_media.named_clip(call, self.clip)
                if source.scene_id == scene.pk:
                    return f"Clip {source.pk} is already kept for scene {scene.number}."
                heard = source.step.line if source.step is not None else ""
                if scene.line and script_words.tidy(heard) != script_words.tidy(scene.line):
                    raise Refused(
                        f"Clip {source.pk} was filmed for a different line. "
                        f"Choose a clip that says scene {scene.number}'s line."
                    )
                reused = reusable_media.use_clip(call, scene, source)
                if not work.says_the_line_as_it_stands(scene, reused):
                    raise Refused(work.stale_clip_reason(scene, reused))
                run = one_agent_scenes.open_run(scene)
                if run is not None:
                    _keep(
                        run.agent_fix,
                        run,
                        reused,
                        snapshot=lifecycle._row(scene),
                        still_wrong="",
                    )
                else:
                    work.finish_with_clip(scene, reused)
        caution = reusable_media.failed_picture_notes([reused.picture] if reused.picture else [])
        answer = f"Kept clip {reused.pk} for scene {self.scene}, reusing clip {self.clip}."
        return answer + (f" {caution}" if caution else "")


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
