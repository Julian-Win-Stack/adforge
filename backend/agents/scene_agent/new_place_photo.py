"""Start a scene from a plain shop photo's real product in a new place (#1510).

A plain photo (the product alone on a plain background) shown as it is looks like a catalogue
page. So the product stays where the photo has it, the picture model draws the place and light
the Producer writes around it, and code pastes the photo's own product pixels back
(jobs/new_place.py). The picture is checked as any starting picture is, beside the shop photo.
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import PIL.Image

from agents.loop import Refused
from agents.models import ToolCall
from chat import picture_progress
from chat.models import Message
from gateway.types import BlockedBySafetyFilter
from jobs import (
    cut_and_send,
    library,
    new_place,
    notices,
    photo_quality,
    real_photo,
    sharpen,
    step_lines,
)
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep

from .draw_starting_picture import current_picture, keep_picture
from .paid_picture import mark_picture_request, recover_picture
from .photos import SelectedPhoto
from .picture_check import check

HOW = "new_place"
FACT = (
    "A plain shop photo (the product alone on a plain background) shown as it is looks like a "
    "catalogue page. So for such a photo code keeps the real product exactly where the photo "
    "has it, the picture model draws the place and light you write around it, and code pastes "
    "the photo's own product pixels back. The product can only appear in the view the photo has."
)
LEAST_WIDTH = 30
MOST_WIDTH = 100


def is_new_place(original: library.LibraryEntry, scene: Scene) -> bool:
    """A plain photo whose product is clear of its top and bottom edges, starting a shot that
    shows the product with no person and no hand, is always put in a new place. One whose
    product reaches those edges is cut, because the model would draw more product; a shot with
    a person or a hand crops or extends its photo as before."""
    return scene.on_screen == "product" and not scene.saved_person_in_shot and is_plain(original)


def is_plain(original: library.LibraryEntry) -> bool:
    """The product alone on a plain background, clear of the photo's top and bottom edges."""
    return original.alone == "yes" and not real_photo.touches_top_or_bottom(original.file)


def own_detail(measurement: photo_quality.PhotoMeasure) -> float:
    """The photo's real detail across, counted as the detail check counts it (an enlarged photo
    holds fewer than its size)."""
    return measurement.measured_width / measurement.enlargement


@dataclass(frozen=True)
class Laying:
    """Where the photo is laid in the frame: `share` of the frame's width, its middle at
    `centre_y` percent of the frame's height; the photo's `size`, and what code changed from
    the call."""

    share: float
    centre_y: int
    size: tuple[int, int]
    changed: tuple[str, ...] = ()

    @property
    def placed(self) -> new_place.Placed:
        return new_place.placement(self.size, self.share, self.centre_y)

    def own_pixels(self, measurement: photo_quality.PhotoMeasure) -> int:
        """The photo's own pixels across the whole frame, counted as the detail check counts
        them (an enlarged photo holds fewer than its size): its real detail across, spread
        over the share of the frame's width it is laid at."""
        return round(own_detail(measurement) * FRAME_WIDTH / self.placed.width)

    def sharpens(self, asked: bool) -> bool:
        """Whether the picture is made from the photo's sharpened copy: the box is on and the
        photo is narrower than the width it is laid at. A photo too big for the sharpening
        model to take quickly is used as it is."""
        width, height = self.size
        return asked and width < self.placed.width and width * height <= sharpen.MOST_PIXELS


def laying(original: library.LibraryEntry, width: int | None, middle: int | None) -> Laying | None:
    """How the photo is laid for the call's `width` (percent of the frame's width) and `middle`
    (percent of its height); None when the photo cannot be opened (making it says why)."""
    try:
        size = real_photo.opened(original.file).size
    except OSError, PIL.Image.DecompressionBombError:
        return None
    changed: list[str] = []
    asked = MOST_WIDTH if width is None else width
    percent = min(max(asked, LEAST_WIDTH), MOST_WIDTH)
    if percent != asked:
        changed.append(f"Code set photo_width to {percent}.")
    if percent < MOST_WIDTH and real_photo.touches_left_or_right(original.file):
        percent = MOST_WIDTH
        changed.append(
            f"Code laid library photo {original.number} across the full width, because the "
            "product reaches its left or right edge."
        )
    centre_y = 50 if middle is None else min(max(middle, 0), 100)
    if middle is not None and centre_y != middle:
        changed.append(f"Code set photo_middle to {centre_y}.")
    return Laying(percent / 100, centre_y, size, tuple(changed))


def _drawn(
    call: ToolCall,
    step: SceneStep,
    original: library.LibraryEntry,
    photo: str,
    place_and_light: str,
    laid: Laying,
) -> new_place.NewPlace:
    """The picture model's place drawn around `photo`, its product's own pixels pasted back;
    a drawing made for this step before a worker restart is reused, not paid for again."""
    scene = step.scene
    drawn = recover_picture(step, new_place.PURPOSE)
    on_drawing: Callable[[], None] | None = None
    if not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists():
        on_drawing = partial(
            picture_progress.start, call, f"{FRAME_WIDTH}x{FRAME_HEIGHT}", step=step
        )
    try:
        return new_place.make(
            scene.job,
            photo,
            place_and_light,
            laid.share,
            laid.centre_y,
            drawn_before=str(drawn.output["file"]) if drawn and drawn.output else None,
            before_drawing=partial(mark_picture_request, step),
            on_drawing=on_drawing,
            checkpoint_key=f"new-place-step-{step.pk}.png",
        )
    except BlockedBySafetyFilter as error:
        notices.post_refused_by_the_filter(
            scene.job, f"library item {original.number}", "its new place wasn't drawn"
        )
        raise Refused(
            f"Library item {original.number}'s new place couldn't be drawn because the "
            "picture service's safety filter refused it."
        ) from error


def widest_keeping(measurement: photo_quality.PhotoMeasure, floor: int) -> int | None:
    """The widest photo_width, in whole percent, that keeps `floor` own pixels across the
    frame; None when even the narrowest does not."""
    widest = min(MOST_WIDTH, int(own_detail(measurement) * 100 / floor))
    return widest if widest >= LEAST_WIDTH else None


def make(
    call: ToolCall,
    window: SceneAgentRun,
    original: library.LibraryEntry,
    place_and_light: str,
    laid: Laying,
    *,
    asked_sharpen: bool,
    step: SceneStep,
) -> ProducedItem:
    """The starting picture: the shop photo (or its sharpened copy) in the drawn place and
    light, checked beside the shop photo and kept with how it was made. Raises
    real_photo.PixelsNotPasted when the photo or the drawing can't be opened."""
    scene = step.scene
    number = original.number
    photo, sharpened = original.file, False
    with step_lines.showing(
        scene.job, step_lines.MAKING_STARTING_PICTURE, scene_step=step, detail=call.why
    ):
        if laid.sharpens(asked_sharpen):
            try:
                photo, sharpened = sharpen.doubled(original.file), True
            except sharpen.SharpeningFailed as error:
                notices.post_notice(
                    scene.job,
                    notices.CLOSE_FRAME_NOT_SHARPENED,
                    f"Scene {scene.number}: put library item {number} in a new place from its "
                    f"own pixels because the photo couldn't be sharpened ({error}).",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
        made = _drawn(call, step, original, photo, place_and_light, laid)
    told = [sharpen.SHARPENED] if sharpened else []
    if made.lined_up and made.note:
        told.append(
            f"In this picture {made.note}, where the photo's pixels differed widely from it."
        )
    if made.lined_up and made.relit:
        told.append(f"In this picture {made.relit}.")
    if not made.lined_up:
        notices.post_notice(
            scene.job,
            notices.NEW_PLACE_NOT_LINED_UP,
            f"Scene {scene.number}: the picture model's copy of library item {number} in its "
            f"new place couldn't be lined up with the photo ({made.note}), so the drawing was "
            "kept as it is.",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
        told.append(
            f"The product in this picture is the picture model's copy of library photo "
            f"{number}, not the photo's own pixels: code couldn't line the two up."
        )
    photos = [
        SelectedPhoto(
            file=original.file,
            line="Image 1: the shop's own product photo",
            library_number=number,
            original_file=original.file,
        )
    ]
    colour = cut_and_send.planned_colour(scene)
    ruling = check(
        scene.job,
        made.file,
        photos,
        scene_step=step,
        colour=colour,
        starting=scene,
        making="starting picture",
    )
    placed = made.placed
    measurement = photo_quality.measure_file(scene.job, original.file)
    return keep_picture(
        call,
        made.file,
        prompt=made.prompt,
        ruling=ruling,
        photos=photos,
        colour=colour,
        form={
            "real_photo": number,
            "how": HOW,
            "place_and_light": place_and_light,
            "placed": [placed.left, placed.top, placed.width, placed.height],
            # Only a lined-up picture holds the photo's own pixels.
            "own_pixels": (laid.own_pixels(measurement) if made.lined_up and measurement else None),
            "lined_up": made.lined_up,
            "shift": [round(made.shift_x, 1), round(made.shift_y, 1)],
            "scale": round(made.scale, 3),
            "line_up_error": None if made.error is None else round(made.error, 2),
            "line_up_points": made.points,
            "sharpen": asked_sharpen,
            "sharpened": sharpened,
        },
        previous_picture=current_picture(call),
        window=window,
        step=step,
        code_changes=tuple(told),
    )
