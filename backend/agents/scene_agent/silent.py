"""Make a product shot from a shop photo fitted to the tall frame or a drawn picture.

Film from one picture by default. Pinned zooms use a previewed crop as their other frame.
The usual scene try (film.py) makes, judges and settles the clip.
"""

from dataclasses import replace
from functools import partial
from typing import ClassVar, Literal

from pydantic import BaseModel, Field, create_model

from agents import execution_boundary
from agents.loop import Refused, Tool, ToolResult
from agents.models import ToolCall
from agents.scene_forms import (
    PULL_BACK,
    SilentMove,
    SilentPictureForm,
    SilentVideoForm,
    silent_video_prompt,
)
from chat import picture_progress
from chat.models import Message
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ToolSpec
from jobs import (
    colours,
    cut_and_send,
    face_swap,
    library,
    library_items,
    notices,
    real_photo,
    step_lines,
    work,
)
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.pace import h3_clip_seconds, h3_planned_clip_seconds
from jobs.scene_look import with_ad_look

from . import lifecycle, media, page_views
from .close_frame import shown_close_frame
from .draw_starting_picture import Pick, current_picture, keep_picture, make_picture, result
from .film import render_try, starting_picture, submit_try
from .instructions import END_PICTURE_GUIDANCE, KEEP_CLIP, SECOND_CLIP
from .paid_picture import mark_picture_request, recover_picture
from .photos import SelectedPhoto, evidence_photos
from .picture_check import check

# What a silent scene starts on, as its plan says.
Start = Literal["real photo", "ai scene"]
REAL_PHOTO: Start = "real photo"
AI_SCENE: Start = "ai scene"

_SILENT_SCENE = """\
You own one tall scene. The plan says who or what is in the shot, \
what happens, what picture it starts from and its length."""
_VOICE_OVER = (
    "Code adds the planned line and the ad's off-camera voice to the clip. "
    "Describe the visuals in the form without writing speech."
)
_MUSIC_ONLY = "H3 films without speech. The app adds the music to the joined ad."
_REAL_PHOTO_START = """\
For a real-photo scene, look at the planned photo before calling use_real_photo. Choose crop \
when there is room for a tall frame around the whole product and everything the shot needs. \
Set focus_x and focus_y at the centre of the intended crop, allowing room for the product \
and everything else the shot needs. If a crop would cut off something \
the shot needs, choose extend when the background can continue cleanly and name what continues \
above and below. If the background is too busy to extend, use give_up with the reason so the \
Producer can plan a drawn shot. Code fits the shop's own photo to the tall frame and keeps \
its pixels. If the fit cannot work, tell the Producer what would be cut off or where the join \
would show, and suggest a drawn shot or another photo."""
_DRAWN_START = """\
Call draw_silent_picture with product photos you pick from the library and the picture form. \
Draw the product as its photos show it. Use your scene's description for its setting and \
who appears."""
_SILENT_FILM = f"""\
Then film_silent. {END_PICTURE_GUIDANCE}
Name what moves as plain visible events. The product keeps its shape. Move the camera, name \
what the light or background does, and keep any person in the shot alive with visible motion. \
Describe a planned action as ordered events that take the whole clip at real speed. Leave out \
restrained, faint, subtle, barely, slight, modest and minimal. Slowly and smoothly can describe \
the camera move.
For a pinned zoom, use show_close_frame before filming. The wide frame shows the whole product. \
The close frame shows the whole product with room around it, or one real detail that fills the \
frame on purpose. If an edge cuts the product by accident, move the centre, go less close or \
go all the way to the detail. Below about 1.8 times closer it reads as a still photo. If the \
whole product does not fit at 1.8 times, end on a detail or pull back from it.
For an exact ending or a drift retry that needs an edited end, use make_end_picture and pass \
its ID to film_silent. For a pinned zoom use push in or pull back with the previewed framing.
For hands or a person doing an action, allow 0.5 to 1 second spare to trim a bad first or last \
moment. A held moment can use a second or more. A zoom pinned to an end picture uses no spare: \
keep its ending and trim from the moving start. A shot of 4 seconds or less from a 5-second \
clip already has spare footage.
Read the clip judge's answer and the frames. Each run can film two clips. {SECOND_CLIP} \
{KEEP_CLIP} \
Every picture and clip result says how many tries the run has used. \
Call give_up with a plain reason, for the producer only, once nothing more can be tried. \
Never ask the owner for anything. A turn must call a tool."""

SILENT_INSTRUCTIONS = "\n\n".join(
    (
        _SILENT_SCENE,
        _MUSIC_ONLY,
        _REAL_PHOTO_START + "\n" + _DRAWN_START,
        _SILENT_FILM,
    )
)


def instructions_for_start(scene: Scene) -> str:
    if not scene.on_screen:
        return SILENT_INSTRUCTIONS
    start = _REAL_PHOTO_START if starts_on(scene) == REAL_PHOTO else _DRAWN_START
    sound = _VOICE_OVER if scene.sound == "voice_over" else _MUSIC_ONLY
    return "\n\n".join((_SILENT_SCENE, sound, start, _SILENT_FILM))


def scene_facts(scene: Scene) -> str:
    """A product shot as the scene agent reads it in the whole plan."""
    plan = scene.silent or {}
    if scene.on_screen:
        start = starts_on(scene)
        if start == REAL_PHOTO:
            start = f"library item {scene.start_photo}, {start}"
        facts = [
            f"Scene {scene.number} (product shot)",
            f"  shows: {scene.shows}",
            f"  starts from: {start}",
            f"  length: {scene.seconds} s",
        ]
        if scene.sound == "voice_over":
            facts.append(f'  voice-over: "{scene.line}"')
    else:
        facts = [
            f"Scene {scene.number} (silent)",
            f"  shows: {scene.shows}",
            f"  starts from: library item {plan['photo']}, {starts_on(scene)}",
            f"  planned movement: {plan['move']}",
            f"  length: {plan['seconds']} s",
        ]
    if scene.overlay:
        facts.append(f'  overlay: "{scene.overlay}" (code draws this on the finished ad)')
    return "\n".join([*facts, *media.reference_facts(scene)])


def starts_on(scene: Scene) -> str:
    """What the silent scene starts on: "real photo" or "ai scene"."""
    stored = (scene.silent or {}).get("start")
    if stored in (REAL_PHOTO, AI_SCENE):
        return str(stored)
    return REAL_PHOTO if scene.starts_from == "real_photo" else AI_SCENE


def clip_seconds(scene: Scene) -> int:
    """Film a voice-over at the speaking pace, or round up a music-only shot's length."""
    if scene.sound == "voice_over":
        return h3_clip_seconds(len(scene.line.split()))
    seconds = scene.seconds if scene.seconds is not None else float((scene.silent or {})["seconds"])
    return h3_planned_clip_seconds(seconds)


class DrawSilentPicture(Tool):
    """Draw this silent scene's starting picture from the product photos you pick, filling
    the picture form. The picture check answers; you see the picture."""

    name: ClassVar[str] = "draw_silent_picture"
    picks: list[Pick] = Field(min_length=1)
    form: SilentPictureForm

    def run(self, call: ToolCall) -> ToolResult:
        assert call.agent_fix is not None
        if starts_on(call.agent_fix.step.scene) == REAL_PHOTO:
            raise Refused("this scene starts on the real photo: call use_real_photo.")
        return make_picture(call, self.form, self.picks)


class PhotoFit(BaseModel):
    """How a shop photo is fitted and checked for a scene."""

    method: real_photo.FitChoice | None = Field(
        default=None,
        description="Choose crop if it preserves the product and everything the shot needs. "
        "Choose extend if they would be cut off and the background can continue cleanly.",
    )
    focus_x: int = Field(
        default=50, ge=0, le=100, description="Crop centre as a percent of the width from the left."
    )
    focus_y: int = Field(
        default=50, ge=0, le=100, description="Crop centre as a percent of the height from the top."
    )
    continues_above: str | None = Field(
        default=None, description="For extend, one short line on what continues above the photo."
    )
    continues_below: str | None = Field(
        default=None, description="For extend, one short line on what continues below the photo."
    )

    def fit_photo(
        self,
        call: ToolCall,
        window: SceneAgentRun,
        original: library.LibraryEntry,
        *,
        step: SceneStep | None = None,
    ) -> ProducedItem:
        """Fit and check the selected photo, preserving its inputs and crop metadata."""
        assert call.agent_fix is not None
        active_step = step or call.agent_fix.step
        scene = active_step.scene
        number = original.number
        above = " ".join((self.continues_above or "").split())
        below = " ".join((self.continues_below or "").split())
        if step is None and self.method == "extend" and not (above and below):
            raise Refused("Describe what continues above and below the photo in two short lines.")
        with step_lines.showing(
            scene.job,
            step_lines.MAKING_STARTING_PICTURE if step is None else "fitting the shop photo",
            scene_step=active_step,
            detail=call.why if step is None else "",
        ):
            try:
                item = face_swap.for_scene(scene, original) if step is None else original
            except face_swap.SavedPersonUnavailable as error:
                raise _saved_person_unavailable(scene, str(error)) from error
            portrait_key = (
                item.source.portrait if isinstance(item.source, library.FaceSwapped) else item.file
            )
            # A try that drew the bands before failing after is answered from its record.
            drawn = (
                recover_picture(step, "extend_real_photo")
                if step is not None
                else (
                    ModelCall.objects.filter(
                        tool_call=call,
                        purpose="extend_real_photo",
                        outcome=ModelCall.Outcome.SUCCEEDED,
                    )
                    .order_by("created_at", "pk")
                    .first()
                )
            )
            try:
                visible = not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
                fitted = real_photo.fit(
                    scene.job,
                    item.file,
                    self.focus_x,
                    self.focus_y,
                    extended=str(drawn.output["file"]) if drawn and drawn.output else None,
                    method=self.method,
                    continues_above=above,
                    continues_below=below,
                    before_extension=partial(mark_picture_request, step) if step else None,
                    checkpoint_key=f"real-photo-step-{step.pk}.png" if step else None,
                    on_drawing=(
                        lambda: picture_progress.start(
                            call,
                            f"{FRAME_WIDTH}x{FRAME_HEIGHT}",
                            step=step or window.agent_fix.step,
                        )
                    )
                    if visible
                    else None,
                )
            except real_photo.PhotoNotFitted as error:
                reason = f"Library item {number} can't start the scene because {error}."
                notices.post_notice(
                    scene.job,
                    notices.REAL_PHOTO_NOT_FITTED,
                    f"Scene {scene.number}. {reason}",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
                raise Refused(reason) from error
            except BlockedBySafetyFilter as error:
                notices.post_refused_by_the_filter(
                    scene.job, f"library item {number}", "its background wasn't extended"
                )
                raise Refused(
                    f"Library item {number}'s background couldn't be extended because the "
                    "picture service's safety filter refused it."
                ) from error
            except real_photo.PixelsNotPasted as error:
                notices.post_notice(
                    scene.job,
                    notices.PIXELS_NOT_PASTED_BACK,
                    f"Scene {scene.number}: library item {number}'s pixels couldn't be pasted back "
                    f"over its extended background ({error}).",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
                raise Refused(
                    f"Library item {number}'s original pixels couldn't be pasted back "
                    f"because {error}."
                ) from error
        if fitted.unaligned:
            notices.post_notice(
                scene.job,
                notices.REAL_PHOTO_NOT_LINED_UP,
                f"Scene {scene.number}: library item {number}'s drawn background couldn't be "
                f"lined up under the photo along its {' and '.join(fitted.unaligned)} "
                f"{'edges' if len(fitted.unaligned) > 1 else 'edge'}, so a seam may show there.",
                Message.Level.PROBLEM,
                scene=scene.number,
            )
        photos = [
            SelectedPhoto(
                file=item.file,
                line="Image 1: the shop's own product photo",
                library_number=original.number,
                original_file=original.file,
            )
        ]
        colour = cut_and_send.planned_colour(scene)
        ruling = check(
            scene.job,
            fitted.file,
            photos,
            scene_step=active_step,
            colour=colour,
            starting=scene,
            making="starting picture",
        )
        return keep_picture(
            call,
            fitted.file,
            prompt=fitted.prompt,
            ruling=ruling,
            photos=photos,
            colour=colour,
            form={
                "real_photo": number,
                "how": fitted.how,
                "focus_x": self.focus_x,
                "focus_y": self.focus_y,
                **({"feather_rows": fitted.feather} if fitted.feather is not None else {}),
                **(
                    {"saved_person_portrait": portrait_key}
                    if step is None and scene.saved_person_in_shot
                    else {}
                ),
            },
            previous_picture=current_picture(call),
            window=window,
            step=step,
        )


class UseRealPhoto(PhotoFit, Tool):
    """Start this real-photo scene on the planned product photo itself: code fits it to the
    tall frame and keeps its pixels, cropped around focus_x, focus_y or with its background
    extended above and below. The picture check answers; you see the picture."""

    name: ClassVar[str] = "use_real_photo"

    @classmethod
    def spec(cls, *, asks_why: bool = False) -> ToolSpec:
        # The agent must choose. Older saved calls still settle with their original arguments.
        offered = super().spec(asks_why=asks_why)
        arguments = create_model(
            cls.__name__,
            __base__=offered.arguments,
            method=(
                real_photo.FitChoice,
                Field(description=cls.model_fields["method"].description),
            ),
        )
        return replace(offered, arguments=arguments)

    def run(self, call: ToolCall) -> ToolResult:
        from . import current_run

        assert call.agent_fix is not None
        scene = call.agent_fix.step.scene
        window = call.scene_run or current_run(call.agent_fix)
        old = scene.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, sent__call=str(call.pk)
        ).first()
        if old is not None:
            return self._result(call, window, old)
        if self.method is None and "method" in call.arguments:
            raise Refused("choose crop or extend for this photo.")
        if starts_on(scene) != REAL_PHOTO:
            raise Refused("this scene is an AI scene: draw it with draw_silent_picture.")
        if window.starting_pictures >= window.starting_picture_limit:
            raise Refused(lifecycle.picture_tries_used_up(window, "starting"))
        planned_photo = scene.start_photo if scene.on_screen else (scene.silent or {}).get("photo")
        if planned_photo is None:
            raise Refused("the scene's plan does not name a starting photo.")
        number = int(planned_photo)
        original = next(
            (each for each in library_items.originals(scene.job) if each.number == number), None
        )
        if original is None:
            raise Refused(f"library item {number} is no longer in the library.")
        return self._result(call, window, self.fit_photo(call, window, original))

    @staticmethod
    def _result(call: ToolCall, window: SceneAgentRun, made: ProducedItem) -> ToolResult:
        from . import finish

        assert call.agent_fix is not None
        scene = call.agent_fix.step.scene
        answer = result(made)
        text = answer.text
        sent = made.sent or {}
        form = sent.get("form") or {}
        if form.get("how") == "extended":
            text += "\nThe extension keeps the same framing at every focus position."

        number = form.get("real_photo")
        ruling = made.ruling or {}
        if (
            ruling.get("status") == "failed"
            and number is not None
            and sent.get("run") == window.pk
            and scene.produced.filter(
                kind=ProducedItem.Kind.STARTING_PICTURE,
                sent__run=window.pk,
                sent__form__real_photo=number,
                ruling__status="failed",
                pk__lt=made.pk,
            ).exists()
        ):
            faults = [
                check["says"]
                for check in ruling.get("answers", {}).values()
                if not check["passes"] and check["says"]
            ]
            reason = " ".join(
                [
                    f"Library item {number} failed two starting-picture checks.",
                    *faults,
                    "Try a drawn shot or another photo.",
                ]
            )
            notices.post_once(
                scene.job, notices.REAL_PHOTO_NOT_FITTED, f"Scene {scene.number}. {reason}"
            )
            finish(call.agent_fix, reason, expected=window, finding=reason)
            text += f"\n{reason}"
        return ToolResult(text=text, pictures=answer.pictures)


def _saved_person_unavailable(scene: Scene, reason: str) -> Refused:
    text = f"Scene {scene.number} couldn't show the saved person in its starting photo: {reason}."
    notices.post_once(scene.job, notices.REAL_PHOTO_SAVED_PERSON_UNAVAILABLE, text)
    return Refused(text)


class FilmSilent(Tool):
    """Film from a starting picture. Use one frame by default, a previewed close frame for
    a pinned zoom, or an explicit edited end picture when the ending needs one. The judge
    answers and you see the clip's frames."""

    name: ClassVar[str] = "film_silent"
    picture: int | None = Field(
        default=None, description="Starting picture ID; omit for the current working picture."
    )
    move: SilentMove = Field(
        default="action",
        description='"push in" ends on the detail, "pull back" starts on it, and "action" '
        "uses the camera and action in the form from any starting picture. Use action for "
        "an unpinned camera move or when supplying an edited end picture.",
    )
    crop_x: int = Field(
        default=50, ge=0, le=100, description="The crop's centre: percent of width from left."
    )
    crop_y: int = Field(
        default=50, ge=0, le=100, description="The crop's centre: percent of height from top."
    )
    closeness: float | None = Field(
        default=None,
        ge=1.5,
        le=2.5,
        description="For a pinned zoom, times closer than the whole frame.",
    )
    end_picture: int | None = Field(
        default=None, description="For an exact ending or drift retry: the edited end picture ID."
    )
    spare_seconds: float = Field(
        default=0,
        ge=0,
        le=2,
        description="Extra room to cut. Rounded to H3's whole seconds, at most 15.",
    )
    form: SilentVideoForm

    def run(self, call: ToolCall) -> ToolResult:
        from . import current_run

        assert call.agent_fix is not None
        fixing = call.agent_fix
        scene = fixing.step.scene
        row = fixing.tries.filter(tool_call=call).first()
        if row is None:
            window = call.scene_run or current_run(fixing)
            if lifecycle.clips_used_up(window):
                raise Refused(lifecycle.CLIP_LIMIT_REACHED)
            if problem := self.form.motion_problem():
                raise Refused(problem)
            try:
                seconds = h3_planned_clip_seconds(clip_seconds(scene) + self.spare_seconds)
            except ValueError as error:
                raise Refused(str(error)) from error
            voice = work.voice_words(scene.job) if scene.sound == "voice_over" else None
            picture = starting_picture(call, self.picture)
            if scene.saved_person_in_shot and starts_on(scene) == REAL_PHOTO:
                portrait = scene.portrait_shown()
                form = (picture.sent or {}).get("form") or {}
                if portrait is None or form.get("saved_person_portrait") != portrait.file:
                    raise _saved_person_unavailable(
                        scene, "this starting picture does not show the current saved person"
                    )
            # The clip judge gets the photos and page views the picture was drawn with.
            evidence = evidence_photos(picture)
            first, last, end = self._frames(call, window, picture)
            prompt = silent_video_prompt(
                self.form,
                shot=scene.number,
                pinned=last is not None,
                action=scene.shows,
                line=scene.line if voice is not None else "",
                voice_words=voice or "",
            )
            prompt = with_ad_look(scene.job, prompt)
            photos = [
                *(photo for photo in evidence if photo.library_number is not None),
                *page_views.drawn_with(picture),
            ]
            colour = cut_and_send.planned_colour(scene)
            labels = page_views.judge_labels(scene.job, photos, colour, scene=scene.number)
            sent = library.SentList(
                colour=colour or colours.NONE,
                pictures=[],
                pieces=[],
                left_out=[],
                recolours=[],
                prompt=prompt,
                mode="start_frame",
                starting_picture=library.StartingPicture(file=first),
                end_picture=library.StartingPicture(file=last) if last else None,
                keep_final_frame=last is not None,
                failed_end_picture_id=(
                    end.pk
                    if end is not None and (end.ruling or {}).get("status") == "failed"
                    else None
                ),
                scene_run=window.pk,
                picture_photos=[
                    library.SentPicture(
                        image=number,
                        tier=library.PAGE_VIEW_TIER if photo.page_view else 2,
                        library_number=photo.library_number,
                        drawn=None,
                        for_=None,
                        label=label,
                        file=photo.file,
                    )
                    for number, (photo, label) in enumerate(zip(photos, labels, strict=True), 1)
                ],
                seconds=seconds,
                voice_words=voice,
            )
            execution_boundary.before_film(call, fixing, picture, end)
            row = submit_try(fixing, call, window, picture, prompt, sent)
        # Read the sound from the submitted try, including when recovering a paid render.
        window = render_try(fixing, row, transcribe=(row.sent or {}).get("voice_words") is not None)
        return lifecycle._told(row, window)

    def _frames(
        self, call: ToolCall, run: SceneAgentRun, picture: ProducedItem
    ) -> tuple[str, str | None, ProducedItem | None]:
        if self.move != "action":
            if self.end_picture is not None:
                raise Refused("Use either a previewed zoom or an edited end picture.")
            if self.closeness is None:
                raise Refused("Name the closeness for the pinned zoom, from 1.5 to 2.5.")
            close = shown_close_frame(call, run, picture, self.crop_x, self.crop_y, self.closeness)
            if close is None:
                raise Refused(
                    "Call show_close_frame with this picture, centre and closeness first."
                )
            if self.move == PULL_BACK:
                return close, picture.file, None
            return picture.file, close, None
        if self.end_picture is None:
            return picture.file, None, None
        end = ProducedItem.objects.filter(
            pk=self.end_picture, kind=ProducedItem.Kind.END_PICTURE, made_from=picture
        ).first()
        if end is None:
            raise Refused("Name an end picture made from this starting picture.")
        return picture.file, end.file, end
