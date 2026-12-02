"""Make a product shot from a shop photo fitted to the tall frame or a drawn picture.

Film from the starting picture by default, with an optional end picture for an exact finish.
The usual scene try (film.py) makes, judges and settles the clip.
"""

from dataclasses import replace
from typing import ClassVar, Literal

from pydantic import Field

from agents import execution_boundary
from agents.loop import Refused, Tool, ToolResult
from agents.models import ToolCall
from agents.scene_forms import (
    NOT_NEEDED,
    SilentMove,
    SilentPictureForm,
    SilentVideoForm,
    silent_video_prompt,
)
from chat.models import Message
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Image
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
from jobs.models import ProducedItem, Scene, SceneAgentRun
from jobs.pace import h3_clip_seconds, h3_planned_clip_seconds

from . import lifecycle, media, page_views
from . import still_shot as stills
from .draw_starting_picture import Pick, current_picture, keep_picture, make_picture, result
from .film import render_try, starting_picture, submit_try
from .give_up import REPLACEMENT_SHOT
from .instructions import CHANGE_APPROACH, KEEP_CLIP, SECOND_CLIP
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
For a real-photo scene, look at the planned photo and choose its fit in use_real_photo. \
Crop first when the whole product and everything the shot needs fit in the tall crop. Centre \
it with focus_x and focus_y, as percentages of the original picture. The crop uses its own \
pixels without drawing anything. Extend only if the crop would cut a needed part and the \
background can continue cleanly. Give one short line each for what continues above and \
below. If cropping would cut a needed part and the background is busy, call hand_back and \
suggest drawing the shot instead. If two fitted pictures of this photo fail their checks, \
code returns the scene to the Producer.\
"""
_DRAWN_START = """\
Call draw_silent_picture with product photos you pick from the library and the picture form. \
Draw the product as its photos show it. Use your scene's description for its setting and \
who appears. When the plan names a shop model to redraw, pick that whole photo with \
redraw_shop_model and keep the same person, clothes, setting and product. Keep the face \
out of frame when the photo allows it."""
_SILENT_FILM = f"""\
Then film_silent. {lifecycle.END_PICTURE_CASES} \
Use make_end_picture and pass its ID to film_silent when a shot needs an exact last frame. \
For a product zoom pinned at both ends, the wide frame shows the whole product. Use \
preview_close_frame with crop_x, crop_y and closeness to see the exact close frame \
before filming. A push in ends on it; a pull back starts on it. Keep the whole product \
with room around it or fill the frame on purpose with the one detail that sells it. \
If a frame edge cuts the product by accident, move the centre, go less close or frame \
just the detail. Less than about 1.8 times closer can read as a still photo. If the whole \
product won't fit at that distance, push in to the detail or pull back from it. \
Name the camera move and what moves as plain visible events. The product keeps its shape. \
The camera, light and background move. A person already in a shop photo can breathe, shift \
a hand or move their hair naturally. Describe the visible events in order so they fill the \
whole source clip at real speed. An action too short for its clip tends to stall or stretch \
out. The Producer can cut to the clean part when the shot plays shorter. In a pinned \
product zoom keep the product where it is. For hands or a person doing an action, request \
0.5 to 1 second of spare footage to trim a poor opening or ending. For a held moment, such \
as light moving across the product, allow 1 second or more. A pinned zoom already has a fixed \
landing: leave spare seconds at zero and let the edit take time from the moving start. A \
shot playing 4 seconds or less already has spare footage in the 5-second minimum clip. \
Leave out movement-weakening words such as restrained, faint, subtle, barely, \
slight, modest and minimal. A camera move may be slow or smooth. \
Read the clip judge's answer and the frames. Each run can film two clips. {CHANGE_APPROACH} \
{SECOND_CLIP} {KEEP_CLIP} \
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


def clip_seconds(scene: Scene, spare_seconds: float = 0) -> int:
    """Round the base clip and any spare footage to H3's supported whole seconds."""
    if scene.sound == "voice_over":
        base = h3_clip_seconds(len(scene.line.split()))
    else:
        planned = scene.seconds if scene.seconds is not None else (scene.silent or {})["seconds"]
        base = h3_planned_clip_seconds(float(planned))
    return h3_planned_clip_seconds(base + spare_seconds)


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


class UseRealPhoto(Tool):
    """Start this real-photo scene on the planned product photo itself: code fits it to the
    tall frame and keeps its pixels, cropped around focus_x, focus_y or with its background
    extended above and below. The picture check answers; you see the picture."""

    name: ClassVar[str] = "use_real_photo"
    fit_method: real_photo.FitMethod | None = Field(
        default=None,
        description='Choose "cropped" if the whole product and the planned framing fit. '
        'Choose "extended" only when the crop would cut something needed and the background '
        "can continue cleanly.",
    )
    focus_x: int = Field(
        default=50, ge=0, le=100, description="The product's centre: percent of width from left."
    )
    focus_y: int = Field(
        default=50, ge=0, le=100, description="The product's centre: percent of height from top."
    )

    above: str = Field(default="", description="One short line on what continues above the photo.")
    below: str = Field(default="", description="One short line on what continues below the photo.")

    def run(self, call: ToolCall) -> ToolResult:
        from . import current_run

        assert call.agent_fix is not None
        scene = call.agent_fix.step.scene
        window = current_run(call.agent_fix)
        old = scene.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, sent__call=str(call.pk)
        ).first()
        if old is not None:
            return self._fitted_answer(call, old, window)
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
        with step_lines.showing(
            scene.job,
            step_lines.MAKING_STARTING_PICTURE,
            scene_step=call.agent_fix.step,
            detail=call.why,
        ):
            try:
                item = face_swap.for_scene(scene, original)
            except face_swap.SavedPersonUnavailable as error:
                raise _saved_person_unavailable(scene, str(error)) from error
            portrait_key = (
                item.source.portrait if isinstance(item.source, library.FaceSwapped) else item.file
            )
            # A try that drew the bands before failing after is answered from its record.
            drawn = (
                ModelCall.objects.filter(
                    tool_call=call, purpose="extend_real_photo", outcome=ModelCall.Outcome.SUCCEEDED
                )
                .order_by("created_at", "pk")
                .first()
            )
            try:
                fitted = real_photo.fit(
                    scene.job,
                    item.file,
                    self.focus_x,
                    self.focus_y,
                    extended=str(drawn.output["file"]) if drawn and drawn.output else None,
                    fit_method=self.fit_method,
                    above=self.above,
                    below=self.below,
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
            scene_step=call.agent_fix.step,
            colour=colour,
            starting=scene,
            making="starting picture",
        )
        made = keep_picture(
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
                **({"saved_person_portrait": portrait_key} if scene.saved_person_in_shot else {}),
            },
            previous_picture=current_picture(call),
        )
        return self._fitted_answer(call, made, window)

    @staticmethod
    def _fitted_answer(call: ToolCall, made: ProducedItem, window: SceneAgentRun) -> ToolResult:
        from . import finish

        assert call.agent_fix is not None and made.scene is not None
        answer = result(made)
        form = (made.sent or {})["form"]
        if form["how"] == "extended":
            answer = replace(
                answer,
                text=answer.text
                + " Changing the focus only moves a crop. It does not change an extended picture.",
            )
        ruling = made.ruling or {}
        if (
            ruling.get("status") == "failed"
            and made.scene.produced.filter(
                kind=ProducedItem.Kind.STARTING_PICTURE,
                sent__run=window.pk,
                sent__form__real_photo=form["real_photo"],
                ruling__status="failed",
            ).count()
            >= 2
        ):
            reason = (
                f"Library item {form['real_photo']} failed its starting-picture check twice. "
                + " ".join(
                    finding["says"]
                    for finding in (ruling["answers"] or {}).values()
                    if not finding["passes"]
                )
            )
            finish(
                call.agent_fix,
                f"{reason} {REPLACEMENT_SHOT}",
                expected=window,
                keep_unselected=False,
            )
            answer = replace(answer, text=f"{answer.text} {reason} {REPLACEMENT_SHOT}")
        return answer


def _saved_person_unavailable(scene: Scene, reason: str) -> Refused:
    text = f"Scene {scene.number} couldn't show the saved person in its starting photo: {reason}."
    notices.post_once(scene.job, notices.REAL_PHOTO_SAVED_PERSON_UNAVAILABLE, text)
    return Refused(text)


class CloseFrame(Tool):
    picture: int | None = Field(
        default=None, description="Starting picture ID; omit for the current working picture."
    )
    crop_x: int = Field(
        default=50, ge=0, le=100, description="The crop's centre: percent of width from left."
    )
    crop_y: int = Field(
        default=50, ge=0, le=100, description="The crop's centre: percent of height from top."
    )
    closeness: float = Field(
        default=2.5, ge=1.5, le=2.5, description="How many times closer than the wide frame."
    )

    def close_frame_label(self, picture: ProducedItem) -> str:
        return (
            f"Close frame of starting picture {picture.pk} "
            f"at ({self.crop_x}%, {self.crop_y}%), {self.closeness}× closer"
        )


class PreviewCloseFrame(CloseFrame):
    """Show the exact close frame for a push in or pull back, without calling a model."""

    name: ClassVar[str] = "preview_close_frame"
    runs_while_paused: ClassVar[bool] = True

    def run(self, call: ToolCall) -> ToolResult:
        assert call.agent_fix is not None
        scene = call.agent_fix.step.scene
        picture = starting_picture(call, self.picture)
        form = (picture.sent or {}).get("form") or {}
        key = stills.crop(
            picture.file,
            self.crop_x,
            self.crop_y,
            self.closeness,
            source=_detail_source(scene, form, evidence_photos(picture)),
        )
        return ToolResult(
            text="Check this close frame before filming. Keep the full product with room "
            "around it or frame one detail deliberately.",
            pictures=[Image(label=self.close_frame_label(picture), key=key)],
        )


class FilmSilent(CloseFrame):
    """Film from one starting picture by default, including a shop photo. Preview the exact
    close frame when pinning a push in or pull back. For an exact last frame or to correct
    drift, you can use an end picture made from the starting picture. The clip judge answers
    and you see the clip's frames."""

    name: ClassVar[str] = "film_silent"
    move: SilentMove = Field(
        default="action",
        description='"action" starts from one picture, whether it is a shop photo or drawn. '
        'For a pinned zoom, "push in" ends on the previewed close frame and "pull back" '
        "starts on it.",
    )
    end_picture: int | None = Field(
        default=None,
        description="Use the ID returned by make_end_picture only for an exact last frame "
        "or to correct drift on a retry.",
    )
    spare_seconds: float = Field(
        default=0,
        ge=0,
        le=2,
        allow_inf_nan=False,
        description="Seconds of extra source footage for an edit, rounded up to H3's whole "
        "seconds within its 5–15-second limit. Leave at zero for pinned zooms, or when a "
        "shot of 4 seconds or less already has spare time in its 5-second source.",
    )
    form: SilentVideoForm

    def run(self, call: ToolCall) -> ToolResult:
        from . import current_run

        assert call.agent_fix is not None
        fixing = call.agent_fix
        scene = fixing.step.scene
        row = fixing.tries.filter(tool_call=call).first()
        if row is None:
            window = current_run(fixing)
            if lifecycle.clips_used_up(window):
                raise Refused(lifecycle.CLIP_LIMIT_REACHED)
            try:
                seconds = clip_seconds(scene, self.spare_seconds)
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
            end = None
            if self.end_picture is not None:
                if self.move != "action":
                    raise Refused("Choose either the previewed zoom or an exact end picture.")
                end = scene.produced.filter(
                    pk=self.end_picture, kind=ProducedItem.Kind.END_PICTURE, made_from=picture
                ).first()
                if end is None:
                    raise Refused("Choose an end picture made from this starting picture.")
            first, last = self._frames(call, picture, end)
            if all(
                not value.strip() or NOT_NEEDED.fullmatch(value)
                for value in (self.form.light, self.form.background)
            ):
                raise Refused("Describe a visible light move or movement in the background.")
            prompt = silent_video_prompt(
                self.form,
                self.move,
                shot=scene.number,
                action=scene.shows,
                line=scene.line if voice is not None else "",
                voice_words=voice or "",
            )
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
        self, call: ToolCall, picture: ProducedItem, end: ProducedItem | None
    ) -> tuple[str, str | None]:
        if self.move == "action":
            return picture.file, end.file if end is not None else None

        from . import current_run

        assert call.agent_fix is not None
        fixing = call.agent_fix
        window = current_run(fixing)
        label = self.close_frame_label(picture)
        preview = fixing.tool_calls.filter(
            tool=PreviewCloseFrame.name,
            created_at__gte=window.created_at,
            finished_at__lt=call.created_at,
            pictures__contains=[{"label": label}],
        ).last()
        if preview is None:
            raise Refused(
                "Call preview_close_frame with this picture, crop centre and closeness. "
                "Look at that frame before calling film_silent."
            )
        close = preview.pictures[0]["key"]
        return (picture.file, close) if self.move == "push in" else (close, picture.file)


def _detail_source(
    scene: Scene, form: dict[str, object], photos: list[SelectedPhoto]
) -> real_photo.DetailSource | None:
    number = form.get("real_photo")
    if number is None:
        return None
    how, focus_x, focus_y = form.get("how"), form.get("focus_x"), form.get("focus_y")
    source = next((photo for photo in photos if photo.library_number == number), None)
    reason = "the original photo or its framing is missing"
    if (
        source is not None
        and (how == "cropped" or how == "extended")
        and isinstance(focus_x, int)
        and isinstance(focus_y, int)
    ):
        try:
            return real_photo.detail_source(source.file, how, focus_x, focus_y)
        except real_photo.OriginalNotReadable as error:
            reason = str(error)
    notices.post_notice(
        scene.job,
        notices.REAL_PHOTO_DETAIL_FELL_BACK,
        f"Scene {scene.number}: cropped the fitted frame for the close view because "
        f"library item {number}'s full-size pixels couldn't be used ({reason}).",
        Message.Level.PROBLEM,
        scene=scene.number,
    )
    return None
