"""Make a silent scene from a shop photo fitted to the tall frame or a drawn picture.

Film either between the picture and a crop, or from a drawn picture alone for an action.
The usual scene try (film.py) makes, judges and settles the clip.
"""

import math
from typing import ClassVar, Literal

from pydantic import Field

from agents.loop import Refused, Tool, ToolResult
from agents.models import ToolCall
from agents.scene_forms import (
    PULL_BACK,
    PUSH_IN,
    SilentMove,
    SilentPictureForm,
    SilentVideoForm,
    silent_video_prompt,
)
from chat.models import Message
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import (
    cut_and_send,
    face_swap,
    library,
    library_items,
    notices,
    real_photo,
    step_lines,
)
from jobs.models import ProducedItem, Scene
from jobs.pace import LONGEST_CLIP_SECONDS, SHORTEST_CLIP_SECONDS

from . import lifecycle, page_views
from . import still_shot as stills
from .draw_starting_picture import Pick, current_picture, keep_picture, make_picture, result
from .film import close_try, render_try, starting_picture, submit_try
from .instructions import SECOND_CLIP
from .photos import SelectedPhoto, evidence_photos
from .picture_check import check

# What a silent scene starts on, as its plan says.
Start = Literal["real photo", "ai scene"]
REAL_PHOTO: Start = "real photo"
AI_SCENE: Start = "ai scene"

_SILENT_SCENE = """\
You own one tall scene filmed without speech. The plan says who or what is in the shot, \
what happens, what picture it starts from and its length."""
_REAL_PHOTO_START = """\
A real-photo scene: call use_real_photo with focus_x and focus_y on the product (percent \
of the photo's width and height), so a crop keeps it whole. Code fits the shop's own photo \
to the tall frame and keeps its pixels, so the buyer sees the exact product."""
_DRAWN_START = """\
Call draw_silent_picture with product photos you pick from the library and the picture form. \
Draw the product as its photos show it. Use your scene's description for its setting and \
who appears."""
_SILENT_FILM = f"""\
Then film_silent. For a shot pinned at both ends, centre the crop on the detail with crop_x \
and crop_y. A push in ends close on it; a pull back starts close. Describe the camera move \
across the whole shot, light travelling over the product, and how the background itself \
moves. Keep the product's position and shape locked. Light or the background may move slowly. \
For an action on a drawn starting picture, choose action: only that picture is pinned and \
the scene's words say what happens. Avoid slowly or gently in an action shot. \
Read the clip judge's answer and the frames. Each run can film two clips. {SECOND_CLIP} \
Every picture and clip result says how many tries the run has used. \
Call give_up with a plain reason, for the producer only, once nothing more can be tried. \
Never ask the owner for anything. A turn must call a tool."""

SILENT_INSTRUCTIONS = "\n\n".join(
    (
        _SILENT_SCENE,
        _REAL_PHOTO_START
        + " If code can't use the photo, it says why and the scene becomes drawn.\n"
        + _DRAWN_START,
        _SILENT_FILM,
    )
)


def instructions_for_start(scene: Scene) -> str:
    if not scene.on_screen:
        return SILENT_INSTRUCTIONS
    start = _REAL_PHOTO_START if starts_on(scene) == REAL_PHOTO else _DRAWN_START
    return "\n\n".join((_SILENT_SCENE, start, _SILENT_FILM))


def scene_facts(scene: Scene) -> str:
    """A silent scene as the scene agent reads it in the whole plan."""
    plan = scene.silent or {}
    facts = [
        f"Scene {scene.number} (silent)",
        f"  shows: {scene.shows}",
        f"  starts from: library item {plan['photo']}, {starts_on(scene)}",
        f"  planned movement: {plan['move']}",
        f"  length: {plan['seconds']} s",
    ]
    if scene.overlay:
        facts.append(f'  overlay: "{scene.overlay}" (code draws this on the finished ad)')
    return "\n".join(facts)


def starts_on(scene: Scene) -> str:
    """What the silent scene starts on: "real photo" or "ai scene"."""
    if scene.on_screen:
        return REAL_PHOTO if scene.starts_from == "real_photo" else AI_SCENE
    return str((scene.silent or {}).get("start", AI_SCENE))


def clip_seconds(scene: Scene) -> int:
    """The whole seconds the video model films for the scene: its planned length, rounded
    up, within what the model films. Assembly cuts it to the planned length."""
    seconds = scene.seconds if scene.seconds is not None else float((scene.silent or {})["seconds"])
    return min(LONGEST_CLIP_SECONDS, max(SHORTEST_CLIP_SECONDS, math.ceil(seconds)))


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
    focus_x: int = Field(
        default=50, ge=0, le=100, description="The product's centre: percent of width from left."
    )
    focus_y: int = Field(
        default=50, ge=0, le=100, description="The product's centre: percent of height from top."
    )

    def run(self, call: ToolCall) -> ToolResult:
        from . import current_run

        assert call.agent_fix is not None
        scene = call.agent_fix.step.scene
        window = current_run(call.agent_fix)
        old = scene.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, sent__call=str(call.pk)
        ).first()
        if old is not None:
            return result(old) if scene.on_screen else _switched_after(scene, result(old))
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
            scene.job, step_lines.MAKING_STARTING_PICTURE, scene_step=call.agent_fix.step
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
                )
            except real_photo.PhotoNotFitted as error:
                raise _drawn_instead(scene, number, str(error)) from error
            except BlockedBySafetyFilter as error:
                notices.post_refused_by_the_filter(
                    scene.job, f"library item {number}", "its background wasn't extended"
                )
                raise _drawn_instead(
                    scene, number, "its background couldn't be extended around it"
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
                raise _drawn_instead(
                    scene, number, "its background couldn't be extended around it"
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
            prompt=real_photo.EXTEND_PROMPT if fitted.how == "extended" else "",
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
        answer = result(made)
        if not scene.on_screen and _failed_real_photos(scene) >= REAL_PHOTO_TRIES:
            # The photo has had its tries: the scene goes on as an AI scene (Julian, Nov 27).
            switch = _drawn_instead(scene, number, "its picture failed its check twice")
            return ToolResult(text=f"{answer.text}\n{switch}", pictures=answer.pictures)
        return answer


# How many of a real-photo scene's pictures may fail their check before it is drawn instead.
REAL_PHOTO_TRIES = 2


def _failed_real_photos(scene: Scene) -> int:
    """How many starting pictures of `scene` made from its real photo failed their check."""
    return sum(
        1
        for picture in scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        if "real_photo" in ((picture.sent or {}).get("form") or {})
        and (picture.ruling or {}).get("status") == "failed"
    )


def _switched_after(scene: Scene, answer: ToolResult) -> ToolResult:
    """`answer`, replayed after a worker stop, still switching the scene to an AI scene, or
    telling the agent it was switched, when its picture's failure used up the photo's tries."""
    scene.refresh_from_db(fields=["silent"])
    if starts_on(scene) == REAL_PHOTO:
        if _failed_real_photos(scene) < REAL_PHOTO_TRIES:
            return answer
        switch = str(
            _drawn_instead(
                scene, int((scene.silent or {})["photo"]), "its picture failed its check twice"
            )
        )
    else:
        switch = "The scene is an AI scene now: draw it with draw_silent_picture."
    return ToolResult(text=f"{answer.text}\n{switch}", pictures=answer.pictures)


def _drawn_instead(scene: Scene, photo: int, why: str) -> Refused:
    """The real photo can't start the scene: it becomes an AI scene, the owner is told, and the
    agent is told to draw it."""
    if scene.on_screen:
        reason = f"Library item {photo} can't start scene {scene.number}: {why}."
        notices.post_once(scene.job, notices.REAL_PHOTO_NOT_USED, reason)
        return Refused(reason)
    Scene.objects.filter(pk=scene.pk).update(silent={**(scene.silent or {}), "start": AI_SCENE})
    notices.post_notice(
        scene.job,
        notices.REAL_PHOTO_NOT_USED,
        f"Scene {scene.number} couldn't start on your photo as it is ({why}), so it starts on "
        "a picture drawn from your photos instead.",
        Message.Level.PROBLEM,
        scene=scene.number,
    )
    return Refused(
        f"library item {photo} can't start the scene: {why}. The scene is an AI scene now: "
        "draw it with draw_silent_picture."
    )


def _saved_person_unavailable(scene: Scene, reason: str) -> Refused:
    text = f"Scene {scene.number} couldn't show the saved person in its starting photo: {reason}."
    notices.post_once(scene.job, notices.REAL_PHOTO_SAVED_PERSON_UNAVAILABLE, text)
    return Refused(text)


class FilmSilent(Tool):
    """Film a current starting picture. Push in or pull back between the
    picture and its crop around crop_x, crop_y, or choose action to film the scene's words
    from a drawn picture alone. The clip judge answers and you see its frames."""

    name: ClassVar[str] = "film_silent"
    picture: int | None = Field(
        default=None, description="Starting picture ID; omit for the current working picture."
    )
    move: SilentMove = Field(
        description='"push in" ends on the detail, "pull back" starts on it, and "action" '
        "pins only a drawn starting picture so the planned action can happen."
    )
    crop_x: int = Field(
        default=50, ge=0, le=100, description="The crop's centre: percent of width from left."
    )
    crop_y: int = Field(
        default=50, ge=0, le=100, description="The crop's centre: percent of height from top."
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
            first, last = self._frames(scene, picture, evidence)
            prompt = silent_video_prompt(self.form, self.move, action=scene.shows)
            photos = [
                *(photo for photo in evidence if photo.library_number is not None),
                *page_views.drawn_with(picture),
            ]
            colour = cut_and_send.planned_colour(scene)
            labels = page_views.judge_labels(scene.job, photos, colour, scene=scene.number)
            sent = library.SentList(
                colour=colour,
                pictures=[],
                pieces=[],
                left_out=[],
                recolours=[],
                prompt=prompt,
                mode="start_frame",
                starting_picture=library.StartingPicture(file=first),
                end_picture=library.StartingPicture(file=last) if last else None,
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
                seconds=clip_seconds(scene),
            )
            row = submit_try(fixing, call, window, picture, prompt, sent)
        # A silent clip has no spoken words to read.
        window = render_try(fixing, row, transcribe=False)
        return close_try(fixing, row, window)

    def _frames(
        self, scene: Scene, picture: ProducedItem, photos: list[SelectedPhoto]
    ) -> tuple[str, str | None]:
        form = (picture.sent or {}).get("form") or {}
        if self.move == "action":
            if starts_on(scene) == REAL_PHOTO or "real_photo" in form:
                raise Refused("Filming an action from one frame needs a drawn starting picture.")
            return picture.file, None
        return stills.frames(
            picture.file,
            PUSH_IN if self.move == "push in" else PULL_BACK,
            self.crop_x,
            self.crop_y,
            source=_detail_source(scene, form, photos),
        )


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
