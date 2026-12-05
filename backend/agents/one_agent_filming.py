"""Film and choose the Producer's own scene clips."""

from decimal import Decimal
from typing import Literal

from django.db import transaction
from django.db.models import QuerySet
from pydantic import Field, StrictInt

from adforge import file_store
from chat import messages
from chat.models import Attachment, Message
from gateway import gateway
from gateway.call_observer import NOT_SUBMITTED
from gateway.models import ModelCall
from gateway.types import RefusedForMoney
from jobs import (
    colours,
    cut_and_send,
    face_swap,
    key_moment,
    library,
    library_items,
    notices,
    owner_parts,
    pace,
    product_only,
    product_options,
    scene_references,
    script_words,
    work,
)
from jobs.cast import speaker
from jobs.models import (
    AgentFixTry,
    ProducedItem,
    ReferenceAdBreakdown,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.picture_rules import SIDE_RULE
from jobs.plan_edits import protected_moment
from jobs.plan_form import ShotPermission, restoring_archived_plan
from jobs.recolour import recolour
from jobs.scene_details import ScenePiece

from . import (
    execution_boundary,
    hard_list,
    one_agent_changes,
    one_agent_note,
    one_agent_pictures,
    one_agent_scenes,
    product_shot_request,
    reusable_media,
    scene_agent,
    step_signals,
)
from .loop import Refused, ToolResult
from .models import ToolCall
from .one_agent_scenes import ClipTriesUsed
from .producer_common import AdTool, _a_checked_scene, whole_ad_reminder
from .scene_agent import lifecycle
from .scene_agent.film import (
    judge_picture_references,
    note_a_judge_failed_pair,
    render_try,
    submit_try,
)
from .scene_agent.keep_clip import CleanSeconds, KeepClip, _keep, _tries, restore_earlier
from .scene_agent.reference import pieces_for, refuse_page_video
from .scene_prompts import (
    PULL_BACK,
    ClipMove,
    pinned_product_motion,
    product_clip_direction,
    prose_video_prompt,
)

CLIP_TRIES = lifecycle.DIRECT_CLIP_TRIES
KEPT_PREVIOUS_CLIP = "The scene keeps its previous clip."
UNCHANGED_THIRD_TRY = (
    "The same action has failed three times. Name the action as the cause and use the recipe above."
)
RETRY_CAUSE = (
    'Before filming again, set cause to "bad luck" for a one-off flaw in a shot the model can '
    'do, or "the action" if what the shot asks it to do caused the flaw. In cause_reason, '
    "say what went wrong and why in one sentence. For bad luck you may film the same action again."
)
RETRY_RECIPE = (
    "If the action caused the flaw, film the same moment another way. Keep the people, the "
    "product, and what happens so the viewer still sees the same moment. Make the product bigger "
    "in the frame. Hold it still and move the camera instead. Film a shorter clip between fixed "
    "first and last pictures. In the new request, name what must stay true where you saw the "
    "defect. Keep the full meaning of the moment. A shop photo or a shot without the person "
    "cannot stand in for it."
)
LAST_FRAME_RETRY = (
    "\nIf the move jumps or rushes near the end, use a smaller change in framing."
    "\nIf it holds still or arrives early, describe how the motion continues to the end."
    "\nIf it bends or warps near the end, choose end frames where the action can finish "
    "naturally. If only the last moments bend, use keep_clip for the clean seconds before them."
)


# The paid request that films a clip.
FILM_PURPOSE = "make_broll_clip"


def submitted_films() -> QuerySet[ModelCall]:
    """The saved receipts from which the worker can recover an already paid clip."""
    return ModelCall.objects.filter(
        purpose=FILM_PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="video_id"
    )


_FILM_RETRY_CLAIM = {"film_retry_claimed": True}


def _claim_unbilled_film_retry(call: ToolCall) -> bool:
    """Use the latest proof of no charge once, before retrying a provider request."""
    attempts = list(
        ModelCall.objects.filter(tool_call=call, purpose=FILM_PURPOSE)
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


def _prepare_unbilled_film_retry(call: ToolCall, row: AgentFixTry, look: str) -> None:
    """Claim the retry and remove the ad look appended by an earlier worker."""
    with transaction.atomic():
        if not _claim_unbilled_film_retry(call):
            raise Refused(
                "The video request was interrupted before its receipt was saved. "
                "It may have been billed. Repeat the request only if the owner asks for a new clip."
            )
        if not look:
            return
        # The plan cannot change while its film step is running.
        shot_prompt = row.video_prompt.removesuffix(f"\n\n{look}")
        if shot_prompt == row.video_prompt:
            return
        assert row.sent is not None and row.step is not None
        row.video_prompt = shot_prompt
        row.sent = row.sent | {"prompt": shot_prompt}
        row.save(update_fields=["video_prompt", "sent"])
        row.step.motion_prompt = shot_prompt
        row.step.save(update_fields=["motion_prompt"])


class FilmScene(AdTool):
    __doc__ = (
        "Film from the scene's starting picture or example library pictures in the background. "
        "A video moment chosen with set_references goes with example pictures. Describe what "
        "happens from the first frame to the last. Code adds the reference, product lock and the "
        "scene's speech or no-speech instructions. Start independent films in one turn. "
        f"You'll see the frames, checks and words heard as each clip finishes. {SIDE_RULE}"
    )

    name = "film"
    scene: int
    description: str = Field(
        description="Describe only what the camera sees in this shot. Put on-screen words on "
        "the words page, never in this description."
    )
    cause: Literal["bad luck", "the action"] | None = Field(
        default=None,
        description="Required after a filmed try with a finding. Leave empty on the first film "
        "or after a clean try.",
    )
    cause_reason: str = Field(
        default="",
        description="After a finding, say what went wrong and why in one sentence.",
    )
    sounds: str = Field(description="The quiet sounds in the scene, apart from any speech.")
    product_movement: str = Field(
        default="",
        description="For a product shot, name what visibly moves besides the camera while the "
        "product stays still. In a pinned push in or pull back, describe only movement in the "
        "light or background.",
    )
    owner_shot_quote: str = Field(
        default="",
        description="Quote the owner's exact instruction if they requested this specific shot.",
    )
    picture: int | None = Field(
        default=None,
        description="Starting picture number in this chat. Null uses this scene's last draw.",
    )
    examples: list[StrictInt] = Field(
        default_factory=list,
        description="Library picture numbers for example-based filming. Use up to 9, "
        "without a starting picture, end picture or close frame.",
    )
    seconds: StrictInt | None = Field(
        default=None,
        description="Source clip length, 5 to 15 whole seconds. Null uses the planned length.",
    )
    end_picture: int | None = Field(
        default=None, description="End picture number made from this starting picture, if needed."
    )
    end_picture_reason: str | None = Field(
        default=None,
        description="For an action with an end picture, say why the last frame must be exact.",
    )
    move: ClipMove = Field(
        default="action", description="Use a previewed frame for a push in or pull back."
    )
    close_frame: int | None = Field(
        default=None,
        description="Close frame number from show_close_frame when moving to or from a crop.",
    )
    owner_asked: bool = Field(default=False, description="True when filming for an owner's change.")

    def run(self, call: ToolCall) -> str:
        try:
            return self._film(call)
        except ClipTriesUsed as refusal:
            notices.post_notice(
                _a_checked_scene(call, self.scene, ad=self.ad).job,
                notices.SCENE_CLIP_TRIES_USED,
                f"Scene {self.scene}: {refusal}",
                Message.Level.PROBLEM,
                scene=self.scene,
            )
            raise

    def _film(self, call: ToolCall) -> str:
        with transaction.atomic():
            step = call.scene_steps.filter(kind=SceneStep.Kind.FILM_SCENE).first()
            if step is None:
                scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
                one_agent_scenes.require_idle_scene(scene)
                run, filing = one_agent_scenes.run_for_making(
                    call, scene, filming=True, owner_asked=self.owner_asked
                )
                if run is not None and run.clips >= CLIP_TRIES:
                    raise ClipTriesUsed()
                previous = latest_film_try(run)
                if previous is not None and not _try_has_finding(previous):
                    previous = None
                if previous is not None and (self.cause is None or not self.cause_reason.strip()):
                    raise Refused(RETRY_CAUSE)
                if one_agent_note.shows_product_only(scene) and not (
                    restoring_archived_plan() or key_moment.replaying_archived_clip()
                ):
                    permission = (
                        product_shot_request.checked(
                            call,
                            self.owner_shot_quote,
                            job=scene.job,
                            scene=scene.number,
                            photo=scene.start_photo,
                        )
                        | scene.owner_shot_permissions
                    )
                    movement = self.product_movement.strip()
                    if not movement and not permission & ShotPermission.STILL_MOTION:
                        raise Refused(
                            "Fill product_movement with what visibly moves besides the camera."
                        )
                    if movement and self.move != "action" and not pinned_product_motion(movement):
                        raise Refused(
                            "For a pinned move, put movement in the light or background. "
                            "Use an action shot if anything in the foreground moves."
                        )
                if scene.people is not None and scene.line and speaker(scene) is None:
                    raise Refused(
                        "Name the one speaker for this line with edit_scene before filming."
                    )
                self.clip_seconds(scene)
                if scene.piece is not None:
                    refuse_page_video(scene, ScenePiece.model_validate(scene.piece))
                examples = self.example_items(scene)
                picture = None if examples else self.starting_picture(scene)
                if (
                    previous is not None
                    and self.cause == "the action"
                    and not _different_shot(previous, picture, scene.shows, self.description)
                ):
                    raise Refused(
                        "Change the starting picture or the shot description before filming again. "
                        + RETRY_RECIPE
                    )
                source = None
                if picture is not None:
                    _, _, end = self.frames(call, picture)
                    reusable_media.check_ancestry(
                        scene, [picture.file, *([end.file] if end else [])]
                    )
                    if (
                        end is not None
                        and not self.owner_asked
                        and not (self.end_picture_reason or "").strip()
                    ):
                        raise Refused(
                            f"Scene {self.scene}'s end picture makes the clip land on that exact "
                            "picture. Everything that moves must end as shown without undoing "
                            "itself. Film from the starting picture alone. To hold the product's "
                            "look after drift, keep it still, use show_close_frame, then choose "
                            "push in or pull back. Or keep the end picture and fill "
                            "end_picture_reason with why it must be exact, such as a page-backed "
                            "result where the product touched."
                        )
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
                    filing=filing,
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

    def example_items(self, scene: Scene) -> list[library.LibraryEntry]:
        if self.examples and (
            self.picture is not None
            or self.end_picture is not None
            or self.close_frame is not None
            or self.move != "action"
        ):
            raise Refused("Choose either example pictures or a starting picture with its frames.")
        if len(self.examples) > library.VIDEO_API_MOST_PICTURES:
            raise Refused(
                f"Use at most {library.VIDEO_API_MOST_PICTURES} example pictures. "
                "Remove some picks."
            )
        if not self.examples:
            if scene.piece is not None:
                raise Refused(
                    "Add example pictures or remove the video reference with set_references "
                    "before filming from a starting picture."
                )
            return []
        if len(set(self.examples)) != len(self.examples):
            raise Refused("List each example picture once.")
        by_number = {item.number: item for item in library.library_of(scene.job)}
        if missing := sorted(set(self.examples) - by_number.keys()):
            raise Refused(f"No library pictures {missing}. Choose pictures from this ad's library.")
        if scene_references.excluded_among(scene, self.examples):
            raise Refused("The owner excluded an example picture. Choose another library picture.")
        hard_list.refuse_part_picture_elsewhere(scene, self.examples)
        hard_list.refuse_how_to_photo(scene.job, self.examples)
        items = [by_number[number] for number in self.examples]
        if len(product_options.usable(scene.job, items)) != len(items):
            raise Refused("Choose example pictures for the product option planned for this ad.")
        if (
            len(items) == library.VIDEO_API_MOST_PICTURES
            and scene.owner_part is not None
            and (part := owner_parts.part_picture(scene)) not in items
            and (part is not None or not execution_boundary.defer_owner_parts(scene.job))
        ):
            raise Refused("Remove an example picture to make room for the owner's part.")
        return items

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


def _examples(
    scene: Scene, items: list[library.LibraryEntry], colour: str
) -> tuple[list[library.SentPicture], list[library.Recolour]]:
    """Prepare the selected photos as the existing cut-out and recolour flows do for clips."""
    sent: list[library.SentPicture] = []
    recolours: list[library.Recolour] = []
    job = scene.job
    own_colour = cut_and_send.in_their_own_colour(job, items)
    reference: int | None = None
    looked_for_reference = False
    for item in items:
        prepared = product_only.for_clip(job, item)
        if isinstance(prepared, product_only.Unusable):
            raise Refused(
                f"Library picture {item.number} could not be cut out. Choose a different example."
            )
        if prepared.alone == "no":
            prepared = face_swap.for_scene(scene, prepared)
        needs_colour = (
            prepared.colour not in (colour, colours.NONE)
            and colour != colours.NONE
            and item.number not in own_colour
        )
        if needs_colour and not looked_for_reference:
            originals = [item for item in library_items.originals(job) if item.kind != "how-to"]
            source_video = scene.piece["video"] if scene.piece is not None else None
            reference = cut_and_send.colour_reference(
                job, originals, source_video, in_ad_colour=colour == cut_and_send.ad_colour(job)
            )
            looked_for_reference = True
        if needs_colour and reference is None:
            notices.post_once(
                job,
                notices.NO_COLOUR_REFERENCE,
                f"Scene {scene.number}: library item {item.number} kept its original colour "
                "because there was no colour reference.",
            )
        elif (
            needs_colour
            and reference is not None
            and reference not in (item.number, prepared.number)
        ):
            changed = recolour(
                job, prepared.number, colour, reference=reference, scene=scene.number
            )
            recolours.append(changed.record)
            prepared = changed.picture
        sent.append(
            library.SentPicture(
                image=len(sent) + 1,
                tier=2,
                label=prepared.label,
                file=prepared.file,
                library_number=item.number,
                drawn=None,
                for_=None,
            )
        )
    return sent, recolours


def film(step: SceneStep) -> ProducedItem:
    call = step.tool_call
    run = call.scene_run
    assert run is not None
    fixing = run.agent_fix
    row = fixing.tries.filter(tool_call=call).first()
    if row is None:
        scene, picture = step.scene, step.picture
        tool = FilmScene.model_validate(call.arguments)
        voice, gender, on_camera = work.scene_speech(scene)
        member = speaker(scene) if on_camera and scene.people else None
        speaking_person = f"{member.name} ({member.looks.rstrip('.')})" if member else ""
        frame_picture = step.made_from or picture
        first, last, end = (
            tool.frames(call, frame_picture) if frame_picture is not None else (None, None, None)
        )
        execution_boundary.before_film(call, fixing, picture, end)
        pieces = pieces_for(scene)
        description = tool.description
        if one_agent_note.shows_product_only(scene) and (
            tool.product_movement.strip() or tool.move != "action"
        ):
            description += f" {product_clip_direction(tool.move, tool.product_movement)}"
        session_id = scene.job.session_id
        if pieces and session_id is not None:
            video = scene.job.product.videos.get(position=pieces[0].video)
            if ReferenceAdBreakdown.objects.filter(session_id=session_id, file=video.file).exists():
                description += (
                    " Use Video 1 for movement and camera direction. Use the product and branding "
                    "from the example pictures. Do not copy the video's people, words or brand."
                )
        prompt = prose_video_prompt(
            description,
            tool.sounds,
            line=scene.line,
            on_camera=on_camera,
            voice_words=voice,
            gender=gender,
            speaker_description=speaking_person,
            has_end=last is not None,
            has_start=first is not None,
            pinned=tool.move != "action",
        )
        colour = cut_and_send.planned_colour(scene)
        examples = tool.example_items(scene)
        if examples:
            one_agent_scenes.prepare_owner_part(scene)
            part = owner_parts.part_picture(scene)
            if part is not None and all(item.number != part.number for item in examples):
                examples.append(part)
        references, recolours = _examples(scene, examples, colour) if examples else ([], [])
        sent = library.SentList(
            colour=colour or colours.NONE,
            pictures=references,
            pieces=pieces,
            left_out=[],
            recolours=recolours,
            prompt=prompt,
            mode="reference" if references else "start_frame",
            starting_picture=library.StartingPicture(file=first) if first else None,
            end_picture=library.StartingPicture(file=last) if last else None,
            end_picture_reason=(tool.end_picture_reason or "").strip() if end is not None else "",
            keep_final_frame=last is not None,
            failed_end_picture_id=(
                end.pk if end and (end.ruling or {}).get("status") == "failed" else None
            ),
            scene_run=run.pk,
            voice_words=voice,
            seconds=tool.clip_seconds(scene),
            picture_photos=judge_picture_references(scene, frame_picture, colour)
            if frame_picture is not None
            else [],
        )
        # Record the notice with the try so a resumed provider request cannot repeat it.
        with transaction.atomic():
            # Before the try is counted: a pause pressed since the step started stops it here
            # with its clip tries untouched, not at the provider request after them.
            gateway.before_paying(FILM_PURPOSE)
            if picture is not None:
                note_a_judge_failed_pair(scene, picture, end)
            row = submit_try(
                fixing,
                call,
                run,
                picture,
                prompt,
                sent,
                background_step=step,
                clip_limit=CLIP_TRIES,
            )
    elif row.clip_id is None and not submitted_films().filter(tool_call_id=call.pk).exists():
        assert row.step is not None
        collected = work.collected_clip_file(row.step)
        if not collected or not file_store.exists(collected):
            _prepare_unbilled_film_retry(call, row, step.scene.job.look)
    render_try(fixing, row, transcribe=bool(step.line), background_step=step, clip_limit=CLIP_TRIES)
    assert row.clip is not None
    return row.clip


def finished(step: SceneStep, clip: ProducedItem | None) -> ToolResult:
    assert clip is not None and step.tool_call.scene_run is not None
    # The raw clip is visible on the card. The chat shows the clip when it is chosen.
    step_signals.say_made(step)
    row = clip.agent_try
    run = step.tool_call.scene_run
    result = lifecycle._told(row, run, clip_limit=CLIP_TRIES)
    words, speech_has_finding = _speech_result(clip, step.line)
    notes = retry_notes(step, row, finding=speech_has_finding or _judge_has_finding(clip))
    filed = one_agent_changes.result(run, step)
    return ToolResult(
        f"Scene {step.scene.number}. {result.text}{words}{notes}{filed}",
        result.pictures,
    )


def _speech_result(clip: ProducedItem, line: str) -> tuple[str, bool]:
    if not line:
        return "", False
    transcript = work.clip_transcript(clip)
    if transcript is None:
        return "\nThe spoken words could not be read back.", True
    heard = transcript.text
    match = script_words.tidy(heard) == script_words.tidy(line)
    read_back = "They match the planned line." if match else "They differ from the planned line."
    return f"\nWords heard: {heard!r}. {read_back}", not match


def _judge_has_finding(clip: ProducedItem) -> bool:
    ruling = clip.ruling or {}
    return ruling.get("verdict") in {"fail", "unsure"} or bool(ruling.get("detail_not_shown"))


def _try_has_finding(attempt: AgentFixTry) -> bool:
    clip, step = attempt.clip, attempt.step
    return clip is not None and (
        _judge_has_finding(clip) or (step is not None and _speech_result(clip, step.line)[1])
    )


def latest_film_try(run: SceneAgentRun | None) -> AgentFixTry | None:
    if run is None:
        return None
    return (
        _tries(run)
        .filter(tool_call__tool=FilmScene.name)
        .select_related("picture", "tool_call")
        .order_by("-number")
        .first()
    )


def retry_needs_cause(run: SceneAgentRun | None) -> bool:
    previous = latest_film_try(run)
    return previous is not None and _try_has_finding(previous)


def retry_notes(step: SceneStep, row: AgentFixTry, *, finding: bool) -> str:
    """Report what the next try can address, including a third try with the same action."""
    if not finding:
        return ""
    run = step.tool_call.scene_run
    number = _scene_try(run, row)
    advice = retry_advice(step.scene, number)
    if number < CLIP_TRIES and (row.sent or {}).get("end_picture"):
        advice += LAST_FRAME_RETRY
    if number == 3 and _unchanged_third_try(step, row):
        advice += f"\n{UNCHANGED_THIRD_TRY}"
    return advice


def _scene_try(run: SceneAgentRun | None, row: AgentFixTry) -> int:
    """The try's number among the scene's clip tries, counting those a run carried on."""
    if run is None:
        return row.number
    in_run = list(_tries(run).order_by("number").values_list("pk", flat=True))
    if row.pk not in in_run:
        return row.number
    clips = SceneAgentRun.objects.values_list("clips", flat=True).get(pk=run.pk)
    return clips - len(in_run) + in_run.index(row.pk) + 1


def _unchanged_third_try(step: SceneStep, row: AgentFixTry) -> bool:
    previous = list(_filmed_tries(step.scene).filter(pk__lt=row.pk)[:2])
    return len(previous) == 2 and all(
        _try_has_finding(attempt) and _shot_description(attempt) == _shot_description(row)
        for attempt in previous
    )


def _filmed_tries(scene: Scene) -> QuerySet[AgentFixTry]:
    return (
        AgentFixTry.objects.filter(
            agent_fix__step__scene=scene, tool_call__tool=FilmScene.name, step__isnull=False
        )
        .select_related("step", "picture", "clip", "tool_call")
        .order_by("-pk")
    )


def _shot_description(attempt: AgentFixTry) -> tuple[str, str]:
    assert attempt.step is not None
    return attempt.step.shows, str(attempt.tool_call.arguments.get("description", "")).strip()


def _different_shot(
    previous: AgentFixTry, picture: ProducedItem | None, shows: str, description: str
) -> bool:
    # Reusing another scene's picture can create a new row for the same file.
    starting_picture = picture.file if picture is not None else None
    previous_picture = previous.picture.file if previous.picture is not None else None
    return starting_picture != previous_picture or (
        shows,
        description.strip(),
    ) != _shot_description(previous)


def _require_different_shot(scene: Scene, run: SceneAgentRun) -> None:
    left = CLIP_TRIES - run.clips
    if left <= 0:
        return
    # A new run can carry this scene's previous tries. Read only the tries in its budget.
    filmed = list(_filmed_tries(scene)[: run.clips])
    if not filmed or filmed[0].clip_id is None:
        return
    if any(
        _different_shot(previous, current.picture, *_shot_description(current))
        for current, previous in zip(filmed, filmed[1:], strict=False)
    ):
        return
    tries = "try" if left == 1 else "tries"
    raise Refused(
        f"Scene {scene.number} has {left} {tries} left. Before giving up, film the same moment "
        "another way with a different starting picture or a changed shot description. "
        "Use keep_clip if the best try already shows the purpose."
    )


def _require_enough_clean_seconds(
    scene: Scene, run: SceneAgentRun, clean_seconds: CleanSeconds
) -> None:
    left = CLIP_TRIES - run.clips
    if left <= 0 or scene.seconds is None:
        return
    start, end = clean_seconds
    duration = Decimal(str(end)) - Decimal(str(start))
    if Decimal(str(scene.seconds)) - duration <= Decimal("0.5"):
        return
    tries = "try" if left == 1 else "tries"
    raise Refused(
        f"Scene {scene.number} has {duration:g} clean seconds, was planned at {scene.seconds:g} "
        f"seconds and has {left} {tries} left. Film again and change what caused the flaw."
        + retry_advice(scene, run.clips)
    )


def retry_advice(scene: Scene, number: int) -> str:
    """Advice for a failed or flawed filmed try, from the ad and scene as saved."""
    action = (
        f"{RETRY_CAUSE}\n{RETRY_RECIPE}"
        if number < CLIP_TRIES
        else "Keep the best take that shows the purpose, or give up if no take shows it."
    )
    return f"\nIdea: {scene.job.idea}\nPurpose: {scene.purpose}\n{action}"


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
                work.require_key_moment_mark_for_replacement(scene, source)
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
    """Finish the run with the best filmed try that shows the scene's purpose. Small flaws
    outside the product can stay when the take shows the purpose. Leave out a wrong-looking
    product or a take that misses the purpose. Keep at least two seconds of the action.
    Use the judge's advice and your own check."""

    scene: int
    try_number: int = Field(
        alias="try", ge=0, description="Try from this run, or 0 for the earlier owner-asked clip."
    )
    key_moment_seconds: CleanSeconds | None = Field(
        default=None,
        description="For the key-moment scene, give the start and end in the clip where its "
        "purpose is visible. At least 0.5 seconds, inside any clean seconds. "
        "Null for other scenes.",
    )

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
            run = _ready_run(scene)
            if self.try_number == 0:
                clip = run.agent_fix.first_clip
                if run.asked_filing_id is None or clip is None:
                    raise Refused("Try 0 is only the earlier clip of an owner-asked remake.")
                snapshot = (
                    lifecycle._row(scene)
                    if clip.step is None
                    else {
                        **clip.step.plan_choices,
                        "line": clip.step.line,
                        "shows": clip.step.shows,
                    }
                )
                label = "the earlier clip"
            else:
                filmed = _tries(run).filter(number=self.try_number, clip__isnull=False).first()
                if filmed is None or filmed.clip is None:
                    raise Refused("Choose a filmed try from this scene's run.")
                clip = filmed.clip
                filmed_plan = filmed.step.plan_choices if filmed.step is not None else {}
                snapshot = {**filmed_plan, **filmed.scene_row}
                label = f"try {self.try_number}"
            words = self.still_wrong.strip()
            note = self._clean_note(clip, words)
            if words and self.clean_seconds is None:
                raise Refused("Give the clean seconds when keeping a clip with findings.")
            marked = self._key_moment_mark(scene, clip)

            def check_restored_scene(restored: Scene) -> None:
                if self.try_number != 0 and self.clean_seconds is not None:
                    _require_enough_clean_seconds(restored, run, self.clean_seconds)

            _keep(
                run.agent_fix,
                run,
                clip,
                snapshot=snapshot,
                still_wrong=words,
                clean_seconds=self.clean_seconds,
                reason="Kept the earlier clip" if self.try_number == 0 else "",
                check_scene=check_restored_scene,
            )
            kept = run.agent_fix.kept
            assert kept is not None
            if marked is not None:
                start, end = marked
                scene.key_moment_seconds = {"clip": kept.pk, "start": start, "end": end}
                scene.save(update_fields=["key_moment_seconds"])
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
                call, run, f"Kept {label} for scene {scene.number}.\n{note}"
            )

    def _key_moment_mark(self, scene: Scene, clip: ProducedItem) -> tuple[float, float] | None:
        if scene.pk != scene.job.key_moment_id:
            if self.key_moment_seconds is not None:
                raise Refused("Give key_moment_seconds only for the key moment scene.")
            return None
        if key_moment.replaying_archived_clip():
            return None
        if self.key_moment_seconds is None:
            raise Refused("Give key_moment_seconds for this scene's key moment before keeping it.")
        try:
            return key_moment.checked_mark(
                self.key_moment_seconds,
                clip.seconds,
                clean_seconds=self.clean_seconds
                or work.clip_time_range(scene.clean_seconds, clip.pk),
            )
        except key_moment.InvalidMark as invalid:
            raise Refused(str(invalid)) from invalid


class GiveUpScene(AdTool):
    """End this run when no take shows the scene's purpose. Say why and what you'll do
    instead. If the scene is a main or key moment, keep the moment in the ad's plan."""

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
            fixing = run.agent_fix
            kept = restore_earlier(fixing, run, scene, fallback_clip=fixing.kept)
            if not kept:
                _require_different_shot(scene, run)
            scene_agent.abandon_run(run, scene, explanation, kept_earlier=kept)
            outcome = (
                KEPT_PREVIOUS_CLIP
                if kept
                else f"Scene {scene.number}'s run ended without a new clip."
            )
            if not kept:
                notices.post_notice(
                    scene.job,
                    notices.SCENE_WITHOUT_CLIP,
                    f"{outcome} {explanation}",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
            moment = protected_moment(scene.job, scene)
            reminder = (
                f" The plan still needs its {moment}. Film this moment another way or replan "
                "and name where it happens now."
                if moment
                else ""
            )
            return scene_agent.checkpoint_ending(
                call, run, f"{outcome} {explanation}{reminder}" + whole_ad_reminder(call, scene.job)
            )
