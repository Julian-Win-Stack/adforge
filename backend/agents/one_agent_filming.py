"""Film and choose the Producer's own scene clips."""

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from functools import cache
from typing import Any, Literal

from django.conf import settings
from django.db import transaction
from django.db.models import Q, QuerySet
from pydantic import (
    BaseModel,
    Field,
    FiniteFloat,
    ModelWrapValidatorHandler,
    PrivateAttr,
    ValidationInfo,
    create_model,
    model_validator,
)

from adforge import file_store
from chat import messages
from chat.models import Attachment, Message
from gateway import gateway
from gateway.call_observer import NOT_SUBMITTED
from gateway.models import ModelCall
from gateway.types import RefusedForMoney, ToolSpec
from jobs import (
    assembly,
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
    BEFORE_FIX_STEP,
    AgentFixTry,
    ProducedItem,
    ReferenceAdBreakdown,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.picture_rules import PICTURE_FIX_FACTS, SIDE_RULE
from jobs.plan_form import ShotPermission, owner_shot_quote_help, restoring_archived_plan
from jobs.recolour import recolour

from . import (
    cut_or_refilm,
    execution_boundary,
    fix_steps,
    hard_list,
    one_agent_changes,
    one_agent_note,
    one_agent_pictures,
    one_agent_scenes,
    product_shot_request,
    reusable_media,
    scene_agent,
    show_pictures,
    step_signals,
)
from .loop import Refused, ToolResult
from .models import PLAN_DETAIL, ToolCall
from .one_agent_scenes import ClipTriesUsed
from .producer_common import AdTool, _a_checked_scene, whole_ad_reminder
from .scene_agent import lifecycle, product_flags, small_in_frame
from .scene_agent.film import (
    judge_picture_references,
    note_a_judge_failed_pair,
    render_try,
    submit_try,
)
from .scene_agent.keep_clip import (
    CleanSeconds,
    KeepClip,
    _keep,
    _tries,
    record_repairs,
    restore_earlier,
)
from .scene_agent.reference import holds_page_video, pieces_for
from .scene_prompts import (
    PULL_BACK,
    PUSH_IN,
    CameraSize,
    CameraTerm,
    ClipMove,
    camera_sentence,
    is_labeled_video_prompt,
    pinned_camera,
    pinned_product_motion,
    product_clip_direction,
    prose_video_prompt,
)

SAME_SCENE_TRIES = 2
CLIP_TRIES = lifecycle.DIRECT_CLIP_TRIES
KEPT_PREVIOUS_CLIP = "The scene keeps its previous clip."
SMALL_PUSH_IN_END = "a slightly closer view of the same scene"
SMALL_PUSH_IN_PACE = "The camera pushes in slowly and evenly throughout the clip."
UNCHANGED_THIRD_TRY = (
    "This third try used the same planned action as try 2. Change the angle, framing or "
    "action for the next try and carry the same purpose."
)
LAST_FRAME_RETRY = (
    "\nIf the move jumps or rushes near the end, go less close or film a longer clip."
    "\nIf the picture holds still or arrives early, name a motion that continues to the end."
    "\nIf it bends or warps near the end, the two frames disagree. Remove anything that must "
    "undo itself before the last frame, such as a moving hand, product or light, or go less "
    "close. If only the last moments bend, use keep_clip for the clean seconds before them."
    "\nChange one thing per try so you can tell what helped."
)
DEFAULT_PRODUCT_MOVEMENT = "Soft light drifts slowly across the background."
FILM_FIRST_LOOK_RULE = (
    "At your first look at the joined ad, only a scene you made in this chat can be redone."
)
FILM_PICTURE_HELP = (
    "Starting picture number in this chat. Null uses this scene's last draw. "
    "A starting picture made before the scene's people, colour, start photo or place "
    "changed is out of date: draw or fit a new one. A person's first portrait, saved after "
    "the picture was made, does not make it out of date. Reuse only a picture that shows "
    "this scene's saved cast."
)
SAME_PICTURE_REASON_HELP = (
    "Only when you film for an owner's change from a starting picture this scene was already "
    "filmed from: why will the same picture give a different result? Any reason is taken as "
    "written. Blank otherwise."
)
SAME_PICTURE_REASON_BLANK = (
    f"Scene {{scene}} was already filmed from this same starting picture. {PICTURE_FIX_FACTS} "
    "To film from this same picture anyway, fill same_picture_reason: why will the same "
    "picture give a different result? Nothing was filmed and no try was used."
)
SAME_PICTURE_REASON_FORM_VERSION = 1
CHECK_WRONG_PROOF_FORM_VERSION = 2
CUT_CANT_FIX_FORM_VERSION = 3
FILM_SECONDS_HELP = (
    "The video model stretches the action to fill its time. Ask a little more than the "
    "action takes at real speed so you can trim the spare time. Null asks a little more than "
    "the planned seconds for a silent clip. Code makes room for any spoken line."
)
FILM_END_PICTURE_HELP = (
    "End picture made from this starting picture, if needed. The clip lands on "
    "this exact picture, so everything that moves must end as shown without undoing itself. "
    "To hold the product's look, preview a crop with show_close_frame and use a pinned move."
)
FILM_ACTIONS_HELP = (
    "What happens from the first frame to the last, in time order. The video model plays face "
    "and feeling words bigger than they are written: a written smile comes out as a wide grin, "
    "and 'her eyes fill' comes out as crying. So write what the person does. Their "
    "eyes stay on what their hands are doing, and go somewhere new only when the body does. What "
    "they are "
    "on is inside the frame. And "
    "leave face and feeling words out: the feeling shows through what they do. When the shop "
    "owner asks for a bigger reaction or a specific gesture, their words decide. A glint, "
    "sparkle or flash written on a gemstone comes out as a white star burst that covers the "
    "stone, while light passing softly over it keeps the stone in view, so write the light that "
    "way unless the shop owner asks for a sparkle."
)
WordsShot = Literal["words must be read", "action shot"]
WORDS_SHOT: WordsShot = "words must be read"
ACTION_SHOT: WordsShot = "action shot"
FILM_WORDS_SHOT_HELP = (
    "Asked when this starting picture was drawn with product words listed. Can a viewer read "
    "those words on a phone in the starting picture, and is this shot there to show them? "
    "Words need not be read in every shot of an ad. "
    f'"{WORDS_SHOT}": the video model redraws the words in every frame, so they hold when the '
    "product stays still and the last frame is pinned with the same words: an end picture "
    "made from this starting picture that shows the same words, or a previewed close frame for "
    "a pinned push in or pull back. The smaller the words, the less the camera moves; a static "
    "camera holds the smallest. "
    f'"{ACTION_SHOT}": the product moves freely. Make no end picture for the words: the video '
    "model lands on an end picture even when the motion has to bend to get there. The words "
    "stay right in the starting picture and are read in a words shot elsewhere. "
    "Null when the starting picture was drawn with no product words listed."
)
FILM_WORDS_SHOT_BLANK = (
    "product_words_shot is empty, and this starting picture was drawn with product words "
    f'listed. Choose the kind of shot. "{WORDS_SHOT}": the product stays still and the last '
    "frame is pinned with the same words, so they hold through the clip. "
    f'"{ACTION_SHOT}": the product moves freely with no end picture for the words; they stay '
    "right in the starting picture and are read in another shot."
)
WORDS_SHOT_CLIP_NOTE = (
    "\nThe words you listed as printed on the product:\n{words}\nCompare them in these frames "
    "with the starting picture. If letters slipped, the next try goes closer or holds the "
    "camera still; never blank the product to get around it."
)
REUSE_CLIP_RULE = (
    "Reuse only a clip that shows this scene's saved cast in its current voice; "
    "for a scene with a line, only a clip filmed saying that same line."
)
KEEP_CLIP_RULE = (
    "A clip made before the scene's line, voice, person or place changed can't be kept: "
    "film again. keep_clip and give_up finish the scene's open filming run; "
    "with none open there is nothing to finish."
)
KEY_MOMENT_HELP = (
    "For the key-moment scene, give the start and end in the clip where "
    f"{key_moment.ON_SCREEN_ACTION}. Code moves the mark inside the clip and its clean seconds "
    "and widens it to 0.5 seconds where possible. Null for other scenes."
)
GIVE_UP_ADVICE = (
    "While tries are left, film a different shot for the same purpose first, with another "
    "starting picture or a changed scene description: an ad with a scene missing is the "
    "costly outcome. Use keep_clip instead when a take already shows the purpose."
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


def _prepare_unbilled_film_retry(step: SceneStep, row: AgentFixTry) -> None:
    """Claim the retry before updating a prompt reserved by an earlier worker."""
    call = step.tool_call
    with transaction.atomic():
        if not _claim_unbilled_film_retry(call):
            raise Refused(
                "The video request was interrupted before its receipt was saved. "
                "It may have been billed. Repeat the request only if the owner asks for a new clip."
            )
        # The plan cannot change while its film step is running.
        look = step.scene.job.look
        shot_prompt = row.video_prompt.removesuffix(f"\n\n{look}") if look else row.video_prompt
        assert row.sent is not None and row.step is not None
        if not is_labeled_video_prompt(shot_prompt):
            sent = library.SentList.model_validate(row.sent)
            voice, gender, on_camera = work.scene_speech(step.scene)
            shot_prompt = _film_prompt(
                step.scene,
                FilmScene.model_validate(call.arguments),
                sent.pieces,
                (voice if sent.voice_words is None else sent.voice_words, gender, on_camera),
                line=row.step.line,
                has_start=sent.starting_picture is not None,
                has_end=sent.end_picture is not None,
            )
        if shot_prompt == row.video_prompt:
            return
        row.video_prompt = shot_prompt
        row.sent = row.sent | {"prompt": shot_prompt}
        row.save(update_fields=["video_prompt", "sent"])
        row.step.motion_prompt = shot_prompt
        row.step.save(update_fields=["motion_prompt"])


class ClipCamera(BaseModel):
    term: CameraTerm = Field(description="The camera move, in the video model's own terms.")
    start_framing: str = Field(description="The framing in the first frame.")
    end_framing: str = Field(
        description="The framing in the last frame. For Static Shot, match the starting framing."
    )
    size: CameraSize = Field(description="How far the camera moves, as small, medium or large.")


# The answer to every film call while STOP_BEFORE_FILMING is on (a pictures-only test).
STOPPED_BEFORE_FILMING = (
    "Filming is switched off on this machine for a pictures-only test, so no clip was made "
    "and nothing was paid. The starting pictures, and end pictures where you want them, are "
    "the result of this test. Finish every scene's pictures. Do not redraw or edit a picture "
    "because of this answer. When every scene has its pictures, tell the owner the pictures "
    "are ready."
)


# Julian, Dec 11 2026 (#1620): told where the Producer reads a finished clip's frames.
SHINY_DARK_FACT = (
    "A shiny surface (polished metal, glass, a mirror finish) can turn dark or black in some "
    "frames, even to the end of the clip, because it mirrors what is in front of it and goes "
    "dark when the light on it is blocked. That is how a real one looks on camera, not "
    "something wrong, so keep those seconds and don't film again for it. The shop owner's "
    "words decide when they ask for it gone."
)


class TinyFilmBlocked(Refused):
    """A film call refused for a tiny product small in its starting picture, with no pinned
    last frame (#1630, ADR 0033). `record` is the developer notice's text."""

    def __init__(self, told: str, record: str) -> None:
        super().__init__(told)
        self.record = record


class FilmScene(AdTool):
    __doc__ = (
        "Film from the scene's starting picture or example library pictures in the background. "
        "A video moment chosen with set_references goes with example pictures. Code uses the "
        "boxes to write the request in the video model's labeled format. It adds the reference, "
        "product lock, the ad's clip look and the scene's speech or no-speech instructions. "
        f"You'll see the frames, checks and words heard as each clip finishes. {SHINY_DARK_FACT} "
        f"{SIDE_RULE} " + FILM_FIRST_LOOK_RULE
    )

    name = "film"
    form_version = CUT_CANT_FIX_FORM_VERSION
    scene: int
    description: str = Field(
        description="Describe the opening frame. Start with 'Live-action' and the shot size, "
        "then give the place and light and who and what is in frame, with their real details. "
        "Put on-screen words on the words page and describe what happens in the actions box."
    )
    camera: ClipCamera | None = Field(
        default=None,
        description="The camera move for this shot. Code writes '[Term] from start to end, "
        "size amplitude.' in the video model's format. For a pinned move, give the framings "
        "and size between the starting picture and the close frame.",
    )
    actions: str = Field(
        default="",
        description=FILM_ACTIONS_HELP,
    )
    sounds: str = Field(
        description="A short list of the sounds in the scene apart from speech. Code sends "
        "this in the soundscape part of the request."
    )
    product_movement: str = Field(
        default="",
        description="For a product shot, name what visibly moves besides the camera while the "
        "product stays still. In a pinned push in or pull back of a product alone, describe only "
        "movement in the light or background. With a person or a hand in the shot, write what "
        "moves in the actions box.",
    )
    owner_shot_quote: str = Field(default="", description=owner_shot_quote_help("description"))
    picture: int | None = Field(
        default=None,
        description=FILM_PICTURE_HELP,
    )
    same_picture_reason: str = Field(default="", description=SAME_PICTURE_REASON_HELP)
    examples: list[int] = Field(
        default_factory=list,
        description="Library picture numbers for example-based filming. Use up to 9, "
        "without a starting picture, end picture or close frame.",
    )
    seconds: int | None = Field(
        default=None,
        description=FILM_SECONDS_HELP,
    )
    end_picture: int | None = Field(
        default=None,
        description=FILM_END_PICTURE_HELP,
    )
    end_picture_reason: str | None = Field(
        default=None,
        description="Optional reason for an exact last frame.",
    )
    check_wrong_proof: str | None = Field(default=None, description=product_flags.PROOF_BOX)
    move: ClipMove = Field(
        default="action", description="Use a previewed frame for a push in or pull back."
    )
    close_frame: int | None = Field(
        default=None,
        description="Close frame number from show_close_frame when moving to or from a crop.",
    )
    owner_asked: bool = Field(default=False, description="True when filming for an owner's change.")
    cut_cant_fix: str = Field(default="", description=cut_or_refilm.REASON_HELP)
    product_words_shot: WordsShot | None = Field(default=None, description=FILM_WORDS_SHOT_HELP)
    fix_step: fix_steps.FixStep = Field(default=None, description=fix_steps.FIX_STEP_BOX)

    _saved_before_words_shot: bool = PrivateAttr(default=False)
    _saved_before_same_picture_reason: bool = PrivateAttr(default=False)
    _saved_before_check_wrong_proof: bool = PrivateAttr(default=False)
    _saved_before_cut_cant_fix: bool = PrivateAttr(default=False)

    @model_validator(mode="wrap")
    @classmethod
    def _saved_without_the_boxes(
        cls, data: Any, handler: ModelWrapValidatorHandler[FilmScene], info: ValidationInfo
    ) -> FilmScene:
        """A call saved before a box existed can still film when run again after a restart."""
        tool = handler(data)
        context = info.context or {}
        if context.get("restarted") and isinstance(data, dict):
            tool._saved_before_words_shot = "product_words_shot" not in data
            tool._saved_before_same_picture_reason = (
                context.get("form_version", 0) < SAME_PICTURE_REASON_FORM_VERSION
                and "same_picture_reason" not in data
            )
            tool._saved_before_check_wrong_proof = (
                context.get("form_version", 0) < CHECK_WRONG_PROOF_FORM_VERSION
                and "check_wrong_proof" not in data
            )
            tool._saved_before_cut_cant_fix = (
                context.get("form_version", 0) < CUT_CANT_FIX_FORM_VERSION
                and "cut_cant_fix" not in data
            )
        return tool

    def run(self, call: ToolCall) -> str:
        if settings.STOP_BEFORE_FILMING:
            return self._stopped_before_filming(call)
        try:
            return self._film(call)
        except TinyFilmBlocked as blocked:
            # Recorded after the call's transaction rolled back: nothing of the call is kept.
            notices.post_notice(
                _a_checked_scene(call, self.scene, ad=self.ad).job,
                notices.TINY_FILM_BLOCKED,
                blocked.record,
                Message.Level.INFO,
                scene=self.scene,
            )
            raise
        except ClipTriesUsed as refusal:
            notices.post_notice(
                _a_checked_scene(call, self.scene, ad=self.ad).job,
                notices.SCENE_CLIP_TRIES_USED,
                f"Scene {self.scene}: {refusal}",
                Message.Level.PROBLEM,
                scene=self.scene,
            )
            raise

    def _stopped_before_filming(self, call: ToolCall) -> str:
        """A pictures-only test: nothing is filmed, but the starting picture the call names is
        posted as filming would post it, so the chat shows what would be filmed (#1970)."""
        # A call with example pictures, or one naming no usable picture, posts nothing and
        # gets the same answer as before #1970: test boxes only, so no notice is recorded.
        if self.examples:
            return STOPPED_BEFORE_FILMING
        try:
            with transaction.atomic():
                scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
                show_pictures.post_filmed(call.session, scene, self.starting_picture(scene))
        except Refused:
            pass
        return STOPPED_BEFORE_FILMING

    def _film(self, call: ToolCall) -> str:
        quote_left_out = False
        page_video_left_out = False
        posted = ""
        step_note = ""
        changes: list[str] = []
        with transaction.atomic():
            step = call.scene_steps.filter(kind=SceneStep.Kind.FILM_SCENE).first()
            if step is not None and call.answer == "made" and call.result:
                return call.result
            if step is None:
                scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
                one_agent_scenes.require_idle_scene(scene)
                run, filing = one_agent_scenes.run_for_making(
                    call, scene, filming=True, owner_asked=self.owner_asked
                )
                if run is not None and run.clips >= CLIP_TRIES:
                    raise ClipTriesUsed()
                if not self._saved_before_cut_cant_fix:
                    cut_or_refilm.require_reason(scene, run, filing, self.cut_cant_fix)
                _, seconds_note = self.seconds_and_note(scene)
                if seconds_note:
                    changes.append(seconds_note)
                if one_agent_note.shows_product_only(scene) and not (
                    restoring_archived_plan() or key_moment.replaying_archived_clip()
                ):
                    quoted = product_shot_request.checked(
                        call,
                        self.owner_shot_quote,
                        job=scene.job,
                        scene=scene.number,
                        photo=scene.start_photo,
                    )
                    quote_left_out = product_shot_request.left_out(self.owner_shot_quote, quoted)
                    permission = quoted | scene.owner_shot_permissions
                    movement = self.product_movement.strip()
                    # A person in the frame has to look alive, so what moves is theirs to choose.
                    alone = not one_agent_note.is_people_shot(scene)
                    if alone and not movement and not permission & ShotPermission.STILL_MOTION:
                        # Saved on the call, so the background step films the same movement.
                        movement = DEFAULT_PRODUCT_MOVEMENT
                        call.arguments = {**call.arguments, "product_movement": movement}
                        call.save(update_fields=["arguments"])
                        changes.append(f"Code filled product_movement: '{movement}'")
                    if (
                        alone
                        and movement
                        and self.move != "action"
                        and not pinned_product_motion(movement)
                    ):
                        raise Refused(
                            "For a pinned move, put movement in the light or background. "
                            "Use an action shot if anything in the foreground moves."
                        )
                if scene.people is not None and scene.line and speaker(scene) is None:
                    raise Refused(
                        "Name the one speaker for this line with edit_scene before filming."
                    )
                page_video_left_out = holds_page_video(scene)
                examples = self.example_items(scene, changes)
                picture = None if examples else self.starting_picture(scene)
                if (
                    picture is not None
                    and not self.same_picture_reason.strip()
                    and not self._saved_before_same_picture_reason
                    and not restoring_archived_plan()
                    and not key_moment.replaying_archived_clip()
                    and one_agent_changes.is_owner_change(call, scene, run, filing)
                    and scene.steps.filter(
                        Q(picture__file=picture.file)
                        | Q(
                            made_from__kind=ProducedItem.Kind.STARTING_PICTURE,
                            made_from__file=picture.file,
                        ),
                        kind=SceneStep.Kind.FILM_SCENE,
                        status=SceneStep.Status.FINISHED,
                    ).exists()
                ):
                    raise Refused(SAME_PICTURE_REASON_BLANK.format(scene=scene.number))
                if (
                    picture is not None
                    and self.product_words_shot is None
                    and not self._saved_before_words_shot
                    and one_agent_scenes.drawn_words(picture)
                ):
                    raise Refused(FILM_WORDS_SHOT_BLANK)
                source = None
                if picture is not None:
                    _, last, end = self.frames(call, picture)
                    self._refuse_an_unpinned_clip(
                        call, scene, picture, has_last_frame=last is not None
                    )
                    if not self._saved_before_check_wrong_proof:
                        product_flags.require_proof_line(
                            call, scene, picture, self.check_wrong_proof
                        )
                    reusable_media.check_ancestry(
                        scene, [picture.file, *([end.file] if end else [])], filming=True
                    )
                    if picture.scene_id != scene.pk:
                        source = picture
                        reusable_media.check_picture_presenter(scene, source)
                        picture = reusable_media.use_picture(call, scene, source)
                    self._note_a_move_past_a_cut_edge(call, scene, source or picture, end)
                    # The chat shows a starting picture only once it is filmed (#1970).
                    posted = show_pictures.post_filmed(call.session, scene, picture)
                boxes_before = scene.said_boxes()
                if self.fix_step is not None:
                    before = one_agent_scenes.run_inputs(scene)
                    step_note = fix_steps.tick(scene, self.fix_step, picture=picture)
                    if (edited := filing or run) is not None:
                        # Keeping an earlier take puts back the boxes that take was filmed with.
                        one_agent_scenes.record_run_edit(edited, before, scene)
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
                if self.fix_step is not None and boxes_before:
                    step.said_boxes = {**step.said_boxes, BEFORE_FIX_STEP: boxes_before}
                    step.save(update_fields=["said_boxes"])
                scene.plan_again()
                if changes:
                    notices.post_notice(
                        scene.job,
                        notices.FILM_ARGUMENTS_FITTED,
                        ". ".join(changes) + ".",
                        Message.Level.INFO,
                        scene=scene.number,
                    )
            if page_video_left_out:
                changes.append(
                    "Code films without the scene's page-video moment: the shop's own "
                    "footage never goes in the ad"
                )
            answer = f"Started filming scene {self.scene}. You'll see the clip when it is ready."
            if changes:
                answer += " " + ". ".join(changes) + "."
            if quote_left_out:
                answer += f" {product_shot_request.LEFT_OUT}"
            if posted:
                answer += f" {posted}"
            if step.made_from is not None:
                answer += (
                    f" Reusing starting picture {step.made_from_id} as starting picture "
                    f"{step.picture_id} for scene {self.scene}."
                )
                if caution := reusable_media.failed_picture_notes([step.made_from]):
                    answer += f" {caution}"
            answer += step_note
            call.result, call.answer = answer, "made"
            call.save(update_fields=["result", "answer"])
            return answer

    def _note_a_move_past_a_cut_edge(
        self, call: ToolCall, scene: Scene, picture: ProducedItem, end: ProducedItem | None
    ) -> None:
        """Count film requests that may show parts missing from the shop photo."""
        if key_moment.replaying_archived_clip() or (self.move != PULL_BACK and end is None):
            return
        form = (picture.sent or {}).get("form") or {}
        cut = (picture.ruling or {}).get(small_in_frame.CUT_EDGES) or form.get(
            small_in_frame.CUT_EDGES
        )
        if not cut:
            return
        asked = f"end picture {end.pk}" if end is not None else "a pull back"
        notices.post_notice(
            scene.job,
            notices.CUT_PHOTO_FILMED_PAST_EDGE,
            f"Scene {scene.number}: film call {call.pk} asks for {asked} from starting picture "
            f"{picture.pk}, a kept real picture that cuts the product off ({cut}).",
            Message.Level.INFO,
            scene=scene.number,
        )

    def _refuse_an_unpinned_clip(
        self, call: ToolCall, scene: Scene, picture: ProducedItem, *, has_last_frame: bool
    ) -> None:
        """Refuse an unpinned clip of a tiny product small in its starting picture (#1630)."""
        if (
            not settings.TINY_FILM_BLOCK
            or small_in_frame.pinned(self.move, has_last_frame)
            or key_moment.replaying_archived_clip()
        ):
            return
        small = small_in_frame.of_tiny(scene.job, picture.ruling)
        if small is None:
            return
        raise TinyFilmBlocked(
            small_in_frame.refusal(small),
            f"Chat {call.session_id}, scene {scene.number}: film call refused, product "
            f"{small.product} of {small.picture} px tall in starting picture {picture.pk}, "
            f"move {self.move}, no pinned last frame.",
        )

    def clip_seconds(self, scene: Scene) -> int:
        return self.seconds_and_note(scene)[0]

    def camera_words(self, *, push_in_without_close_frame: bool = False) -> str:
        camera = self.camera
        if push_in_without_close_frame:
            start = "" if camera is None else camera.start_framing
            return (
                f"{pinned_camera(PUSH_IN, start, SMALL_PUSH_IN_END, 'small')} {SMALL_PUSH_IN_PACE}"
            )
        if self.move != "action":
            if camera is None:
                return pinned_camera(self.move)
            return pinned_camera(self.move, camera.start_framing, camera.end_framing, camera.size)
        if camera is None:
            return ""
        return camera_sentence(camera.term, camera.start_framing, camera.end_framing, camera.size)

    def seconds_and_note(self, scene: Scene) -> tuple[int, str]:
        """The clip's whole seconds, and what code changed to make them usable."""
        count = len(scene.line.split())
        if count and (problem := pace.h3_line_problem(count)):
            raise Refused(f"{problem} Shorten the line or split it across scenes.")
        asked = self.seconds
        if asked is None:
            if scene.seconds is None:
                asked = pace.h3_clip_seconds(count) if count else pace.SHORTEST_CLIP_SECONDS
            else:
                asked = pace.h3_planned_clip_seconds(
                    min(max(scene.seconds, 0), pace.LONGEST_CLIP_SECONDS), spoken=bool(count)
                )
        minimum = pace.SHORTEST_SPOKEN_CLIP_SECONDS if count else pace.SHORTEST_CLIP_SECONDS
        seconds = min(max(asked, minimum), pace.LONGEST_CLIP_SECONDS)
        if count and pace.h3_line_problem(
            count, cut_seconds=min(seconds, pace.h3_clip_seconds(count))
        ):
            seconds = pace.h3_clip_seconds(count)
        planned = scene.seconds is not None and 0 < scene.seconds <= pace.LONGEST_CLIP_SECONDS
        if (self.seconds is not None or planned) and seconds == asked:
            return seconds, ""
        return seconds, f"Code set the clip to {seconds} seconds"

    def starting_picture(self, scene: Scene) -> ProducedItem:
        if self.picture is not None:
            picture = reusable_media.starting_picture(scene, self.picture)
            if picture.scene_id != scene.pk:
                return picture
        return one_agent_scenes.starting_picture(scene, self.picture)

    def example_items(
        self, scene: Scene, changes: list[str] | None = None
    ) -> list[library.LibraryEntry]:
        changes = [] if changes is None else changes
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
            if scene.piece is not None and not holds_page_video(scene):
                raise Refused(
                    "Add example pictures or remove the video reference with set_references "
                    "before filming from a starting picture."
                )
            return []
        numbers = list(dict.fromkeys(self.examples))
        if len(numbers) != len(self.examples):
            changes.append("Code removed a repeated example picture")
        by_number = {item.number: item for item in library.library_of(scene.job)}
        if missing := sorted(set(self.examples) - by_number.keys()):
            raise Refused(f"No library pictures {missing}. Choose pictures from this ad's library.")
        if scene_references.excluded_among(scene, self.examples):
            raise Refused("The owner excluded an example picture. Choose another library picture.")
        hard_list.refuse_part_picture_elsewhere(scene, self.examples)
        hard_list.refuse_how_to_photo(scene.job, self.examples)
        items = [by_number[number] for number in numbers]
        if len(product_options.usable(scene.job, items)) != len(items):
            raise Refused("Choose example pictures for the product option planned for this ad.")
        if (
            len(items) == library.VIDEO_API_MOST_PICTURES
            and scene.owner_part is not None
            and (part := owner_parts.part_picture(scene)) not in items
            and (part is not None or not execution_boundary.defer_owner_parts(scene.job))
        ):
            # The background step adds the part's picture after the examples.
            dropped = items.pop()
            changes.append(
                f"Code left out example {dropped.number} to make room for the owner's part picture"
            )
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
                if self.move == PUSH_IN and one_agent_pictures.answered_no_close_frame(
                    call, picture
                ):
                    return picture.file, None, None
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


def _film_prompt(
    scene: Scene,
    tool: FilmScene,
    pieces: list[library.SentPiece],
    speech: tuple[str, str, bool],
    *,
    line: str,
    has_start: bool,
    has_end: bool,
) -> str:
    voice, gender, on_camera = speech
    member = speaker(scene) if on_camera and scene.people else None
    speaking_person = f"{member.name} ({member.looks.rstrip('.')})" if member else ""
    keep: list[str] = []
    if one_agent_note.shows_product_only(scene) and (
        tool.product_movement.strip() or tool.move != "action"
    ):
        alone = not one_agent_note.is_people_shot(scene)
        keep.append(product_clip_direction(tool.move, tool.product_movement, alone=alone))
    session_id = scene.job.session_id
    if pieces and session_id is not None:
        video = scene.job.product.videos.get(position=pieces[0].video)
        if ReferenceAdBreakdown.objects.filter(session_id=session_id, file=video.file).exists():
            keep.append(
                "Use Video 1 for movement and camera direction. Use the product and branding "
                "from the example pictures. Do not copy the video's people, words or brand."
            )
    detail = (scene.job.chosen_plan or {}).get(PLAN_DETAIL) or {}
    return prose_video_prompt(
        tool.description,
        tool.sounds,
        line=line,
        on_camera=on_camera,
        voice_words=voice,
        gender=gender,
        speaker_description=speaking_person,
        has_end=has_end,
        has_start=has_start,
        pinned=has_end and tool.move != "action",
        camera=tool.camera_words(
            push_in_without_close_frame=has_start and not has_end and tool.move == PUSH_IN
        ),
        actions=tool.actions,
        keep=" ".join(keep),
        look=str(detail.get("clip_look") or ""),
    )


def film(step: SceneStep) -> ProducedItem:
    call = step.tool_call
    run = call.scene_run
    assert run is not None
    fixing = run.agent_fix
    row = fixing.tries.filter(tool_call=call).first()
    if row is None:
        scene, picture = step.scene, step.picture
        tool = FilmScene.model_validate(call.arguments)
        speech = work.scene_speech(scene)
        frame_picture = step.made_from or picture
        first, last, end = (
            tool.frames(call, frame_picture) if frame_picture is not None else (None, None, None)
        )
        execution_boundary.before_film(call, fixing, picture, end)
        pieces = pieces_for(scene)
        prompt = _film_prompt(
            scene,
            tool,
            pieces,
            speech,
            line=scene.line,
            has_start=first is not None,
            has_end=last is not None,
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
            voice_words=speech[0],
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
            if frame_picture is not None and tool.move == PUSH_IN and last is None:
                notices.post_notice(
                    scene.job,
                    notices.PUSH_IN_WITHOUT_CLOSE_FRAME,
                    f"Scene {scene.number}: filming a small push in from starting picture "
                    f"{frame_picture.pk} with no close frame.",
                    Message.Level.INFO,
                    scene=scene.number,
                )
    elif row.clip_id is None and not submitted_films().filter(tool_call_id=call.pk).exists():
        assert row.step is not None
        collected = work.collected_clip_file(row.step)
        if not collected or not file_store.exists(collected):
            _prepare_unbilled_film_retry(step, row)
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
    words = ""
    speech_has_finding = False
    if step.line:
        transcript = work.clip_transcript(clip)
        if transcript is None:
            words = "\nThe spoken words could not be read back."
            speech_has_finding = True
        else:
            heard = transcript.text
            match = script_words.tidy(heard) == script_words.tidy(step.line)
            speech_has_finding = not match
            read_back = (
                "They match the planned line." if match else "They differ from the planned line."
            )
            words = f"\nWords heard: {heard!r}. {read_back}"
    ruling = clip.ruling or {}
    has_finding = (
        speech_has_finding
        or ruling.get("verdict") in {"fail", "unsure"}
        or bool(ruling.get("detail_not_shown"))
    )
    notes = retry_notes(step, row, finding=has_finding)
    filed = one_agent_changes.result(run, step)
    now = scene_now_line(step.scene, finishing=step)
    return ToolResult(
        f"Scene {step.scene.number}. {result.text}{words}{_words_shot_note(step)}{notes}"
        f"{filed}{now}",
        result.pictures,
    )


def _words_shot_note(step: SceneStep) -> str:
    """For a words shot: the listed words to compare in the frames, and the next step."""
    if step.tool_call.arguments.get("product_words_shot") != WORDS_SHOT:
        return ""
    picture = step.made_from or step.picture
    words = one_agent_scenes.drawn_words(picture) if picture is not None else ""
    return WORDS_SHOT_CLIP_NOTE.format(words=words) if words else ""


def scene_now_line(scene: Scene, *, finishing: SceneStep | None = None) -> str:
    """The scene's state after a try, a kept clip or a reused one, as its own line."""
    return f"\nScene {scene.number} now: {one_agent_note.scene_now(scene, finishing=finishing)}"


def retry_notes(step: SceneStep, row: AgentFixTry, *, finding: bool) -> str:
    """Report what the next try can address, including a third try with the same action."""
    run = step.tool_call.scene_run
    number = _scene_try(run, row)
    steps, say_next = fix_steps.after_take(step.scene, row, tries_left=number < CLIP_TRIES)
    advice = retry_advice(step.scene, number, steps=steps if say_next else "") if finding else ""
    if run is not None and not say_next and _unchanged_third_try(step, row, run):
        advice += f"\n{UNCHANGED_THIRD_TRY}"
    if finding and row.clip_id is not None and (row.sent or {}).get("end_picture"):
        advice += LAST_FRAME_RETRY
    if steps and not say_next:
        advice += f"\n{steps}"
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


def _unchanged_third_try(step: SceneStep, row: AgentFixTry, run: SceneAgentRun) -> bool:
    if _scene_try(run, row) != SAME_SCENE_TRIES + 1:
        return False
    previous = _filmed_tries(step.scene).filter(pk__lt=row.pk).first()
    return previous is not None and not _different_shot(row, previous)


def _filmed_tries(scene: Scene) -> QuerySet[AgentFixTry]:
    return (
        AgentFixTry.objects.filter(
            agent_fix__step__scene=scene, tool_call__tool=FilmScene.name, step__isnull=False
        )
        .select_related("step", "picture")
        .order_by("-pk")
    )


def _different_shot(filmed: AgentFixTry, previous: AgentFixTry) -> bool:
    assert filmed.step is not None and previous.step is not None
    # Reusing another scene's picture can create a new row for the same file.
    starting_picture = filmed.picture.file if filmed.picture is not None else None
    previous_picture = previous.picture.file if previous.picture is not None else None
    return starting_picture != previous_picture or filmed.step.shows != previous.step.shows


def shortfall_note(
    scene: Scene,
    run: SceneAgentRun,
    clean_seconds: CleanSeconds | None,
    *,
    can_refilm: bool,
    action_cut: bool = False,
) -> str:
    """How long a kept clean stretch plays against the scene's plan, and how to make up the
    time. For an action cut, account for any lost time. For other cuts, allow half a second."""
    if clean_seconds is None or scene.seconds is None:
        return ""
    start, end = clean_seconds
    duration = Decimal(str(end)) - Decimal(str(start))
    planned = Decimal(str(scene.seconds))
    missing = planned - duration
    if missing <= (0 if action_cut else Decimal("0.5")):
        return ""
    plays = (
        f"\nScene {scene.number} will play {float(duration):g} seconds of its planned "
        f"{float(planned):g}."
    )
    unit = "second" if missing == 1 else "seconds"
    if action_cut:
        return (
            plays + f" To make up the {float(missing):g} {unit}, let a neighbouring scene whose "
            "action is still going play longer with set_cut_windows. If none has more action, "
            "add a short shot the story is still missing with add_scene."
        )
    left = CLIP_TRIES - run.clips if can_refilm else 0
    again = f"film again ({left} {'try' if left == 1 else 'tries'} left)" if left > 0 else ""
    if scene.line and work._keeps_clip_sound(scene):
        # The join cuts speech at the clean stretch's end, and no other shot can bring it back.
        return (
            plays
            + f" Words of its line after {float(end):g} seconds are cut in the join."
            + (f" To keep the whole line, {again}." if again else "")
        )
    ways = "let a neighbouring scene with spare clean footage play longer with set_cut_windows"
    return (
        plays
        + f" To make up the {float(missing):g} {unit}, {ways}"
        + (f", or {again}." if again else ".")
    )


def retry_advice(scene: Scene, number: int, *, steps: str = "") -> str:
    """Advice for a failed or flawed filmed try, from the ad and scene as saved. `steps`, what a
    shot on the fix steps is told, takes the place of what to try next."""
    if steps:
        phase = f"try {number} of {CLIP_TRIES}"
    elif number <= SAME_SCENE_TRIES:
        phase = f"the scene as written, try {number} of {SAME_SCENE_TRIES}"
    else:
        phase = f"a different scene with the same purpose, try {number - SAME_SCENE_TRIES} of 2"
    if number < SAME_SCENE_TRIES:
        action = (
            "Fix what went wrong in this scene first. Try a bigger view of the "
            "product or an edit to the starting picture."
        )
    elif number < CLIP_TRIES:
        action = (
            "Try a different scene that shows the same purpose. A new angle or "
            "framing can carry it."
        )
    else:
        action = "Keep the best take that shows the purpose, or give up if no take shows it."
    if steps:
        action = steps if number < CLIP_TRIES else f"{action}\n{steps}"
    return f"\nIdea: {scene.job.idea}\nPurpose: {scene.purpose}\nThis was {phase}. {action}"


def _ready_run(scene: Scene) -> SceneAgentRun:
    one_agent_scenes.require_idle_scene(scene)
    run = one_agent_scenes.open_run(scene)
    if run is None:
        raise Refused(f"Scene {scene.number} has no open run to finish.")
    return run


class ReuseSceneClip(AdTool):
    __doc__ = (
        "Keep another scene's saved clip for this scene. Use its clip number from the answer "
        "that made it or from read_ad. "
        "Use set_cut_windows to choose the part that plays here. " + REUSE_CLIP_RULE
    )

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
        assert reused.scene_id is not None
        answer = f"Kept clip {reused.pk} for scene {self.scene}, reusing clip {self.clip}."
        return (
            answer
            + (f" {caution}" if caution else "")
            + scene_now_line(Scene.objects.get(pk=reused.scene_id))
        )


class _SeenFirst(BaseModel):
    """The last base so Pydantic puts these boxes first in the Producer's form."""

    seen_in_frames: str = Field(
        default="",
        description="Write what happens in the try you keep, second by second as seen in its "
        "frames. Say when the action starts, when it is over and what looks wrong. Fill the "
        f"boxes below from what you see here. {SHINY_DARK_FACT}",
    )
    action_over_at: FiniteFloat | None = Field(
        default=None,
        description="The second in this clip when its action is over, from what you wrote above. "
        "Use null when the action runs to the end. The video model fills spare time with slow "
        "motion or a held frame, so code trims the kept stretch to about "
        f"{pace.SECONDS_PAST_THE_ACTION:g} seconds after the action and tells you its bounds.",
    )


@cache
def _require_frame_account(offered: type[BaseModel]) -> type[BaseModel]:
    """Require the box in the offered form while still running older saved calls."""
    description = _SeenFirst.model_fields["seen_in_frames"].description
    return create_model(
        offered.__name__, __base__=offered, seen_in_frames=(str, Field(description=description))
    )


class KeepSceneClip(AdTool, KeepClip, _SeenFirst):
    __doc__ = (
        "Finish the run with the best filmed try that shows the scene's purpose. Small flaws "
        "outside the product can stay when the take shows the purpose. About two clean seconds "
        "helps the viewer read a shot. You can keep a shorter stretch, and the answer says how "
        "long it will play and how to handle the missing time. Film again instead when the "
        "fault sits in the moment the shot exists for or the product looks wrong. "
        "Use the judge's advice and your own check. " + KEEP_CLIP_RULE
    )

    scene: int
    try_number: int = Field(
        alias="try", ge=0, description="Try from this run, or 0 for the earlier owner-asked clip."
    )
    key_moment_seconds: CleanSeconds | None = Field(
        default=None,
        description=KEY_MOMENT_HELP,
    )

    @classmethod
    def spec(cls, *, asks_why: bool = False) -> ToolSpec:
        offered = super().spec(asks_why=asks_why)
        return replace(offered, arguments=_require_frame_account(offered.arguments))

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
                        **clip.step.scene_choices(),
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
                filmed_plan = filmed.step.scene_choices() if filmed.step is not None else {}
                snapshot = {**filmed_plan, **filmed.scene_row}
                label = f"try {self.try_number}"
            words = self.still_wrong.strip()
            note, clean_seconds, clean_repair = self._clean_note(clip, words)
            if words and clean_seconds is None:
                raise Refused("Give the clean seconds when keeping a clip with findings.")
            marked, mark_note = self._key_moment_mark(scene, clip, clean_seconds)
            kept_bounds = clean_seconds or work.clip_time_range(scene.clean_seconds, clip.pk)
            restored = _keep(
                run.agent_fix,
                run,
                clip,
                snapshot=snapshot,
                still_wrong=words,
                clean_seconds=clean_seconds,
                reason="Kept the earlier clip" if self.try_number == 0 else "",
            )
            kept = run.agent_fix.kept
            assert kept is not None
            # The selected try can restore a different line, sound choice, and length.
            action_cut, action_note = self._action_cut(restored, kept, kept_bounds)
            if action_cut is not None:
                start, end = action_cut
                restored.clean_seconds = {"clip": kept.pk, "start": start, "end": end}
                restored.save(update_fields=["clean_seconds"])
                marked, mark_note = self._key_moment_mark(restored, kept, action_cut)
            shortfall = shortfall_note(
                restored,
                run,
                action_cut or clean_seconds,
                can_refilm=self.try_number != 0,
                action_cut=action_cut is not None,
            )
            record_repairs(restored, clean_repair, mark_note)
            if marked is not None:
                start, end = marked
                restored.key_moment_seconds = {"clip": kept.pk, "start": start, "end": end}
                restored.save(update_fields=["key_moment_seconds"])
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
                call,
                run,
                f"Kept {label} for scene {scene.number}.\n{note}{action_note}{shortfall}"
                + (f"\n{mark_note}" if mark_note else "")
                + scene_now_line(Scene.objects.get(pk=scene.pk)),
            )

    def _action_cut(
        self, scene: Scene, clip: ProducedItem, bounds: Sequence[float] | None
    ) -> tuple[CleanSeconds | None, str]:
        over_at, clip_end = self.action_over_at, clip.seconds
        if over_at is None or clip_end is None:
            return None, ""
        if scene.line and work._keeps_clip_sound(scene):
            return (
                None,
                "\nThe action cut was skipped because this clip carries the scene's spoken line.",
            )
        start, end = bounds or (0.0, clip_end)
        stop = min(
            Decimal(str(over_at)) + Decimal(str(pace.SECONDS_PAST_THE_ACTION)),
            Decimal(str(clip_end)),
        )
        if (
            stop >= Decimal(str(end))
            or stop - Decimal(str(start)) < Decimal(1) / assembly.FRAME_RATE
        ):
            return None, ""
        return [start, float(stop)], (
            f"\nThe action is over at {over_at:g} s. The kept stretch is {start:g} to "
            f"{float(stop):g} s of this clip."
        )

    def _key_moment_mark(
        self, scene: Scene, clip: ProducedItem, clean_seconds: CleanSeconds | None
    ) -> tuple[tuple[float, float] | None, str]:
        """The key moment's mark, and what code changed in it."""
        if scene.pk != scene.job.key_moment_id:
            if self.key_moment_seconds is not None:
                return None, (
                    f"Code ignored key_moment_seconds: scene {scene.number} is not the key moment."
                )
            return None, ""
        if key_moment.replaying_archived_clip():
            return None, ""
        if self.key_moment_seconds is None:
            raise Refused("Give key_moment_seconds for this scene's key moment before keeping it.")
        try:
            return key_moment.fixed_mark(
                self.key_moment_seconds,
                clip.seconds,
                clean_seconds=clean_seconds or work.clip_time_range(scene.clean_seconds, clip.pk),
            )
        except key_moment.InvalidMark as invalid:
            raise Refused(str(invalid)) from invalid


class GiveUpScene(AdTool):
    __doc__ = (
        "End this run when no take shows the scene's purpose. Say why and what you'll do instead. "
        "You can reshape the ad or carry the purpose in another scene. " + GIVE_UP_ADVICE
    )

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
            return scene_agent.checkpoint_ending(
                call, run, f"{outcome} {explanation}" + whole_ad_reminder(call, scene.job)
            )
