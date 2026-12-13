"""Start a scene from a plain shop photo's real product in a new place (#1510).

A plain photo (the product alone on a plain background) shown as it is looks like a catalogue
page. So the product stays where the photo has it, the picture model draws the place and light
the Producer writes around it, and code pastes the photo's own product pixels back
(jobs/new_place.py). The picture is checked as any starting picture is, beside the shop photo.
"""

import io
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import numpy as np
import PIL.Image
import PIL.ImageOps

from adforge import file_store
from agents.loop import Refused
from agents.models import ToolCall
from chat import picture_progress
from chat.models import Message
from gateway.types import BlockedBySafetyFilter
from jobs import (
    body_measure,
    cut_and_send,
    library,
    library_items,
    new_place,
    notices,
    photo_quality,
    product_cut_out,
    real_photo,
    scene_pictures,
    sharpen,
    step_lines,
)
from jobs import (
    cast as ad_cast,
)
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.plan_form import PHOTO_DETAIL_FACT

from . import zoomed_guide
from .draw_starting_picture import current_picture, keep_picture
from .paid_picture import mark_picture_request, recover_picture
from .photos import SelectedPhoto
from .picture_check import check

logger = logging.getLogger(__name__)

HOW = "new_place"
FACT = (
    "A plain shop photo (the product alone on a plain background) shown as it is looks like a "
    "catalogue page. So for such a photo code keeps the real product exactly where the photo "
    "has it, the picture model draws the place and light you write around it, and code pastes "
    "the photo's own product pixels back. The product can only appear in the view the photo has."
)
# Prototype (real product in scene, Julian Dec 11 2026): the agent may ask for the real product
# in any shot, people too, from a sharp photo of the product alone on any background.
IN_SCENE_FACT = (
    "real_product_in_scene puts the shop's real product into a scene the picture model draws "
    "around it, people allowed: code cuts the product out of a sharp shop photo (the product "
    "alone on any background, or worn or held: then only the product is cut, without skin, "
    "fingers or the chain), lays it in the frame at the size frame_shows_cm makes (photo_width "
    "when the product's real size is unknown) and where photo_middle says, the "
    "picture model draws the scene you write in place_and_light around it, and code pastes the "
    "photo's own pixels of the product's solid body back over the model's copy. A chain, cord or "
    "strap is drawn by the model so it fits the scene, and so are the person, pose, place and "
    "light. So the photo's pose, chain length and who wears it do not matter: it fits "
    "any shot that sees the product's main part from the same side as the photo does, whole, "
    "with nothing in front of it, such as a pendant on a neck or a bottle on a table. "
    "It does not fit a product that is used, bent, worn as cloth or held in a closed hand: draw "
    "those with draw_scene_picture, where the model draws the product. The picture model "
    "sees the cast portraits and, for scenes named in match_scenes, those shots' current "
    "pictures, so people, clothes, hair, room and light stay matched to other shots of the "
    "ad by naming them there. The pasted product keeps its photo's angle, light and "
    "reflections: a polished product shows the place it was photographed in, a product "
    "photographed at an angle stays at that angle, and light that changes its colour (warm "
    "light making silver look gold) gives a wrong-colour product. So for a shot on a person, "
    "a photo of the product straight-on in plain light (a white or studio background, a size "
    "chart's product picture) pastes cleanly, and one taken at an angle or outdoors comes out "
    "turned or pale. " + PHOTO_DETAIL_FACT
)
LEAST_WIDTH = 30
# A product laid in a scene with people may be small in the frame (a pendant on a neck).
LEAST_WIDTH_IN_SCENE = 5
# Prototype (matched shots): other shots of the ad the picture model keeps this one matched to.
MOST_MATCHED = 2
MATCH_LINE = (
    "another shot of this ad: keep the same people, their clothes and hair, the room and the "
    "light; don't copy its framing, its pose or its product."
)


def current_scene_picture(job: Job, number: int) -> ProducedItem | str:
    """Scene `number`'s latest finished starting picture, or why there is none to match."""
    scene = job.scenes.filter(number=number).first()
    if scene is None:
        return f"the ad has no scene {number}"
    picture = (
        scene.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, step__status=SceneStep.Status.FINISHED
        )
        .exclude(file="")
        .order_by("-created_at", "-pk")
        .first()
    )
    if picture is None:
        return f"scene {number} has no starting picture yet"
    if why := scene_pictures.mismatch(picture, scene):
        return f"scene {number}'s starting picture is out of date: {why}"
    return picture


def matched_refusal(job: Job, scene: int, numbers: list[int]) -> str:
    """Why match_scenes can't be used as given, before any paid call; empty when it can."""
    if len(numbers) > MOST_MATCHED:
        return f"Name at most {MOST_MATCHED} scenes in match_scenes."
    if scene in numbers:
        return "match_scenes names other scenes of this ad, not this one."
    if len(set(numbers)) != len(numbers):
        return "Name each scene in match_scenes once."
    for number in numbers:
        found = current_scene_picture(job, number)
        if isinstance(found, str):
            return (
                f"match_scenes can't use scene {number}: {found}. Name a scene with a current "
                "starting picture, or leave it out."
            )
    return ""


def matched(job: Job, numbers: list[int]) -> list[tuple[str, str]]:
    """The (picture key, line) of each named scene's current picture, for the picture model."""
    pictures = []
    for number in numbers:
        found = current_scene_picture(job, number)
        if isinstance(found, ProducedItem):
            pictures.append((found.file, f"scene {number}'s picture, {MATCH_LINE}"))
    return pictures


MOST_WIDTH = 100


def is_new_place(original: library.LibraryEntry, scene: Scene, asked: bool = False) -> bool:
    """A plain photo whose product is clear of its top and bottom edges, starting a shot that
    shows the product with no person and no hand, is always put in a new place. One whose
    product reaches those edges is cut, because the model would draw more product. Prototype:
    when the call asks for the real product in the scene, a photo of the product alone on any
    background whose product's body is clear of those edges is put in a new place too, people
    allowed."""
    if asked:
        return in_scene_photo(original)
    return scene.on_screen == "product" and not scene.saved_person_in_shot and is_plain(original)


def in_scene_photo(original: library.LibraryEntry) -> bool:
    """A photo of the product alone (any background), or a cut of a worn or held photo around
    its main part (`in_scene_entry`), whose product's solid body, as the cut-out model finds
    it, is clear of the photo's top and bottom edges."""
    try:
        boxed = product_cut_out.saved_box(original.file) is not None
        if original.alone != "yes" and not boxed:
            return False
        _, body = product_cut_out.body_of(original.file)
    except Exception:
        return False
    return (
        bool(body.any())
        and not product_cut_out.reaches_top_or_bottom(body)
        and not product_cut_out.reaches_cut_edge(original.file, body)
    )


# Prototype: a worn or held photo is cut to a square this many times its main part's longer
# side around it, and that cut is used as the photo.
CROP_AROUND = 3.0


def in_scene_entry(job: Job, original: library.LibraryEntry) -> library.LibraryEntry:
    """For real_product_in_scene: a photo where the product is worn or held becomes a cut of
    the photo around the product's main part (found by the vision finder), with the cut-out
    then made only around it, so no skin, finger or cloth comes along. A photo of the product
    alone, or one whose main part isn't found, is returned as it is."""
    if original.alone == "yes" or product_cut_out.saved_box(original.file) is not None:
        return original
    try:
        found = zoomed_guide.find_main_part(job, original.file, original.number)
    except Exception as error:
        logger.warning("Main part not found in photo %s: %s", original.number, error)
        return original
    if found is None:
        return original
    with PIL.Image.open(io.BytesIO(file_store.read(original.file))) as opened:
        picture = PIL.ImageOps.exif_transpose(opened).convert("RGB")
    width, height = picture.size
    box_w, box_h = (found.right - found.left) * width, (found.bottom - found.top) * height
    side = max(16, min(round(CROP_AROUND * max(box_w, box_h)), width, height))
    middle_x = (found.left + found.right) / 2 * width
    middle_y = (found.top + found.bottom) / 2 * height
    x0 = min(max(round(middle_x - side / 2), 0), width - side)
    y0 = min(max(round(middle_y - side / 2), 0), height - side)
    buffer = io.BytesIO()
    picture.crop((x0, y0, x0 + side, y0 + side)).save(buffer, format="PNG")
    key = file_store.save(f"in-scene/photo-{original.number}.png", buffer.getvalue())
    product_cut_out.remember_box(
        key,
        (
            (found.left * width - x0) / side,
            (found.top * height - y0) / side,
            (found.right * width - x0) / side,
            (found.bottom * height - y0) / side,
        ),
    )
    return original.model_copy(update={"file": key})


def _library_file(job: Job, number: int, fallback: str) -> str:
    """The file of library item `number` as the library holds it."""
    held = {item.number: item.file for item in library_items.originals(job)}
    return held.get(number, fallback)


def cut_product_height(original: library.LibraryEntry, share: float) -> int | None:
    """For a worn or held photo's cut (`in_scene_entry`): how tall the product's main part is
    in the frame when the cut is laid `share` of the frame's width; None for other photos."""
    box = product_cut_out.saved_box(original.file)
    if box is None:
        return None
    _, top, _, bottom = box
    return round((bottom - top) * share * FRAME_WIDTH)


CUT_WIDTH_FACT = (
    "For a worn or held photo with real_product_in_scene, the photo laid is a square cut "
    "around the product (its main part's longer side is about 60 percent of the cut), not the "
    "whole photo. When the product's real size is known, frame_shows_cm sets its size, not "
    "photo_width."
)

# Prototype (true size): the agent says how many cm of the real scene the frame's width shows
# where the product is, and code lays the product at the length its real millimetres make there.
FRAME_CM_FACT = (
    "With real_product_in_scene, for a product whose real size is known: how many centimetres "
    "of the real scene the frame's width shows where the product is. Code lays the product at "
    "the size its real millimetres make at that framing and tells the picture model the same "
    "scale, so people, hands and faces are drawn to it; photo_width is then not used for size. "
    "As a guide: fingertips about 8, a hand about 15, a neck and collarbones about 25, head and "
    "shoulders about 45, waist up about 70, two people side by side about 120."
)
FRAME_CM_BLANK = (
    "Give frame_shows_cm: how many centimetres of the real scene the frame's width shows where "
    "the product is (a neck and collarbones about 25, head and shoulders about 45). Code lays "
    "the real product at the size its {mm:g} mm make at that framing."
)
LEAST_FRAME_CM = 3.0
MOST_FRAME_CM = 400.0
# The product is never laid shorter than this (frame pixels): below it the cut-out shrinks to a
# blob that neither the picture model nor the line-up can hold as a product.
LEAST_PRODUCT_PX = 6
# Under this length the product's design can't show; the answer says so.
SMALL_PRODUCT_PX = new_place.TRUE_SIZE_LEAST_PX
# Typical adult sizes (cm across) told to the picture model as shares of the frame's width.
BODY_SIZES = (
    ("fingertip", 1.6),
    ("hand across the palm", 8.0),
    ("neck", 11.0),
    ("head", 15.0),
    ("shoulders", 40.0),
)


def product_mm(job: Job) -> float | None:
    """The product's main part's longest side in millimetres, when the page gives it."""
    mm = (job.product.product_look_parts or {}).get("longest_side_mm")
    if isinstance(mm, bool) or not isinstance(mm, int | float) or mm <= 0:
        return None
    return float(mm)


def scale_line(frame_cm: float) -> str:
    """The scale in body terms for the picture model: the two or three adult sizes that fit
    the framing, as shares of the frame's width."""
    fitting = [(name, cm) for name, cm in BODY_SIZES if cm / frame_cm <= 1.0]
    named = sorted(fitting, key=lambda each: -each[1])[:3]
    if not named:
        named = [BODY_SIZES[0]]
    shares = "; ".join(
        f"{name} (about {cm:g} cm) about {round(cm / frame_cm * 100)}%" for name, cm in named
    )
    return (
        f" The frame's width shows about {frame_cm:g} cm of the real scene, so these parts of "
        f"an adult span this much of the frame's width: {shares}. "
        "Draw every person, hand and face at that scale, "
        "and keep the product exactly the size and place it has on the canvas: that is its "
        "real size."
    )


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
    # Prototype (true size): the frame's width in real cm when code set the size from it.
    frame_cm: float | None = None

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


def _reaches_sides(original: library.LibraryEntry, cut_out: bool) -> bool:
    """Whether the product reaches the photo's left or right edge: by the cut-out model's body
    for the real product in a scene (any background), else by the plain background."""
    if not cut_out:
        return real_photo.touches_left_or_right(original.file)
    body = product_cut_out.rigid(product_cut_out.soft_mask(original.file))
    columns = np.flatnonzero(body.any(axis=0))
    edge = product_cut_out.EDGE
    return bool(len(columns)) and (columns[0] <= edge or columns[-1] >= body.shape[1] - 1 - edge)


def laying(
    original: library.LibraryEntry,
    width: int | None,
    middle: int | None,
    least: int = LEAST_WIDTH,
) -> Laying | None:
    """How the photo is laid for the call's `width` (percent of the frame's width) and `middle`
    (percent of its height); None when the photo cannot be opened (making it says why)."""
    try:
        size = real_photo.opened(original.file).size
    except OSError, PIL.Image.DecompressionBombError:
        return None
    changed: list[str] = []
    asked = MOST_WIDTH if width is None else width
    percent = min(max(asked, least), MOST_WIDTH)
    if percent != asked:
        changed.append(f"Code set photo_width to {percent}.")
    if percent < MOST_WIDTH and _reaches_sides(original, least < LEAST_WIDTH):
        percent = MOST_WIDTH
        changed.append(
            f"Code laid library photo {original.number} across the full width, because the "
            "product reaches its left or right edge."
        )
    centre_y = 50 if middle is None else min(max(middle, 0), 100)
    if middle is not None and centre_y != middle:
        changed.append(f"Code set photo_middle to {centre_y}.")
    return Laying(percent / 100, centre_y, size, tuple(changed))


def true_size_laying(
    original: library.LibraryEntry,
    mm: float,
    frame_cm: float,
    width: int | None,
    middle: int | None,
) -> Laying | None:
    """Prototype (true size): the photo laid so its product's solid body (the body that is
    pasted) is as long as `mm` makes it in a frame whose width shows `frame_cm` of the real
    scene; None when the photo cannot be opened (making it says why)."""
    try:
        size = real_photo.opened(original.file).size
    except OSError, PIL.Image.DecompressionBombError:
        return None
    _, body = product_cut_out.body_of(original.file)
    rows, columns = np.nonzero(body)
    if not len(rows):
        return None
    longest = max(int(rows.max() - rows.min()) + 1, int(columns.max() - columns.min()) + 1)
    changed: list[str] = []
    cm = min(max(frame_cm, LEAST_FRAME_CM), MOST_FRAME_CM)
    if cm != frame_cm:
        changed.append(
            f"Code set frame_shows_cm to {cm:g}: a frame's width shows between "
            f"{LEAST_FRAME_CM:g} and {MOST_FRAME_CM:g} cm of a real scene."
        )
    wanted = mm / 10 / cm * FRAME_WIDTH
    target = min(max(wanted, LEAST_PRODUCT_PX), FRAME_WIDTH)
    share = min(target * size[0] / (longest * FRAME_WIDTH), MOST_WIDTH / 100)
    centre_y = 50 if middle is None else min(max(middle, 0), 100)
    if middle is not None and centre_y != middle:
        changed.append(f"Code set photo_middle to {centre_y}.")
    laid = Laying(share, centre_y, size, (), cm)
    length = round(longest * laid.placed.width / size[0])
    changed.append(
        f"Code laid the product {length} px long: its real {mm:g} mm in a frame showing {cm:g} cm."
    )
    if wanted > FRAME_WIDTH or length < round(target) - 1:
        changed.append(
            f"At this framing the real product would be {round(wanted)} px long, more than "
            "the photo laid at the frame's full width gives, so it is laid at full width."
        )
    elif wanted < LEAST_PRODUCT_PX:
        changed.append(
            f"At this framing the real product would be under {LEAST_PRODUCT_PX} px, so code "
            f"laid it at {LEAST_PRODUCT_PX} px."
        )
    if length < SMALL_PRODUCT_PX:
        changed.append(
            f"At this framing the real product is only {length} px long, so its design can't "
            "show; a closer framing (fewer cm) shows it."
        )
    if width is not None:
        changed.append("photo_width was not used: frame_shows_cm sets the size.")
    return Laying(share, centre_y, size, tuple(changed), cm)


def _drawn(
    call: ToolCall,
    step: SceneStep,
    original: library.LibraryEntry,
    photo: str,
    place_and_light: str,
    laid: Laying,
    in_scene: bool = False,
    match_scenes: tuple[int, ...] = (),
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
    people: list[tuple[str, str]] = []
    if in_scene:
        cast = {member.name: member for member in ad_cast.members(scene.job)}
        for name, item in ad_cast.scene_portraits(scene).items():
            member = cast.get(name)
            identity = f" ({member.identity()})" if member is not None else ""
            people.append(
                (
                    item.file,
                    f"the face and appearance of {name}{identity}, who is in the scene; take "
                    "only the person from it.",
                )
            )
        people.extend(matched(scene.job, list(match_scenes)))
    try:
        return new_place.make(
            scene.job,
            photo,
            place_and_light,
            laid.share,
            laid.centre_y,
            people=people,
            no_people=not in_scene,
            scale=scale_line(laid.frame_cm) if laid.frame_cm is not None else None,
            true_size=laid.frame_cm is not None,
            # Prototype (true size by the body): with people in the scene, the product's true
            # size is set by the person as drawn (the model frames people its own way).
            measure_person=partial(body_measure.person_scale, scene.job) if in_scene else None,
            mm=product_mm(scene.job),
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
    in_scene: bool = False,
    match_scenes: tuple[int, ...] = (),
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
                box = product_cut_out.saved_box(original.file)
                if box is not None:
                    # The sharpened copy of a worn or held photo's cut keeps its box.
                    product_cut_out.remember_box(photo, box)
            except sharpen.SharpeningFailed as error:
                notices.post_notice(
                    scene.job,
                    notices.CLOSE_FRAME_NOT_SHARPENED,
                    f"Scene {scene.number}: put library item {number} in a new place from its "
                    f"own pixels because the photo couldn't be sharpened ({error}).",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
        made = _drawn(call, step, original, photo, place_and_light, laid, in_scene, match_scenes)
    told = [sharpen.SHARPENED] if sharpened else []
    if made.lined_up and made.note:
        told.append(
            f"In this picture {made.note}, where the photo's pixels differed widely from it."
        )
    if made.lined_up and made.found.startswith(new_place.STAND_IN):
        notices.post_notice(
            scene.job,
            notices.NEW_PLACE_STAND_IN,
            f"Scene {scene.number}: library item {number}: {made.loose} ({made.found}).",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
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
            # The library's own file, also when a worn or held photo was used as a cut around
            # the product (in_scene_entry): the picture stays current until that photo changes.
            original_file=_library_file(scene.job, number, original.file),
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
    if made.lined_up and made.body_box is not None:
        # Prototype: the pasted product's size in the frame is known from the paste, for the
        # video fact and the small-in-frame film rule (zoomed_guide).
        told.append(pasted_fact(number, None if made.error is None else round(made.error, 1)))
        if made.loose:
            told.append(f"In this picture {made.loose}.")
        if made.sized:
            told.append(f"In this picture {made.sized}.")
        if made.relit:
            told.append(f"In this picture {made.relit}.")
        ruling = {
            **held(ruling),
            "real_product": True,
            "product_height_px": made.body_box[3] - made.body_box[1],
            "picture_height_px": FRAME_HEIGHT,
        }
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
            # Prototype (true size): the pasted product's size against the laid size, and the
            # warp that brought the copy there; the matrix below is the pasted one, so later
            # pictures re-paste this size.
            "pasted_scale": round(made.pasted_scale, 3),
            "warp": made.warp,
            "sized": made.sized,
            "true_scale": made.true_scale,
            "body_size": made.person,
            "line_up_error": None if made.error is None else round(made.error, 2),
            "line_up_points": made.points,
            "sharpen": asked_sharpen,
            "sharpened": sharpened,
            "in_scene": in_scene,
            "match_scenes": list(match_scenes),
            "matrix": made.matrix,
            "body_mask": made.body_mask,
            "pasted_photo": made.photo,
            "body_box": made.body_box,
            "found": made.found,
            "relit": made.relit,
        },
        previous_picture=current_picture(call),
        window=window,
        step=step,
        code_changes=tuple(told),
    )


def holds_paste(picture: ProducedItem | None) -> bool:
    """Prototype: whether `picture`'s product is the shop's real pixels pasted by code."""
    form = ((picture.sent or {}).get("form") or {}) if picture is not None else {}
    return bool(form.get("matrix") and form.get("body_mask") and form.get("pasted_photo"))


FITTED = ("cropped", "extended")
# A cut-out covering more of the frame than this is not one product (a person, a scene).
MOST_BODY_SHARE = 0.5


def holds_own_photo(picture: ProducedItem | None) -> bool:
    """Prototype: whether `picture` is a shop photo of the product alone fitted to the frame."""
    if picture is None:
        return False
    form = (picture.sent or {}).get("form") or {}
    if form.get("how") not in FITTED or form.get("real_photo") is None:
        return False
    return picture.job.product.library.filter(number=form["real_photo"], alone="yes").exists()


def _own_photo_paste(source: ProducedItem) -> dict[str, object] | None:
    """For a shop photo fitted to the frame: the picture itself as the photo to paste from, its
    product's body as the cut-out model finds it, laid where it is (no move)."""
    if not holds_own_photo(source):
        return None
    try:
        with PIL.Image.open(io.BytesIO(file_store.read(source.file))) as opened:
            frame = opened.convert("RGB").resize(
                (FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS
            )
        key = real_photo.save_picture(frame, "fitted-before-edit.png")
        _, body = product_cut_out.body_of(key)
    except Exception:
        return None
    if not body.any() or body.mean() / 255 > MOST_BODY_SHARE:
        return None
    return {
        "pasted_photo": key,
        "body_mask": product_cut_out.save_mask(body, "fitted-body.png"),
        "matrix": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
    }


def paste_into(source: ProducedItem, key: str, name: str) -> tuple[str, dict[str, object]] | str:
    """Prototype (real product in scene): a picture the model made from `source`, a picture
    holding the pasted real product (an edit or an end picture), gets the real product pasted
    again over the model's copy: the new key and the form keys that say where; or why not."""
    import numpy as np

    form = (source.sent or {}).get("form") or {}
    if not holds_paste(source):
        made = _own_photo_paste(source)
        if made is None:
            return "the picture it was edited from holds no shop photo of the product alone"
        form = made
    found = new_place.find_and_paste(
        str(form["pasted_photo"]),
        str(form["body_mask"]),
        key,
        np.asarray(form["matrix"], np.float32),
        name=name,
        locate=partial(zoomed_guide.find_copy_box, source.job, str(form["pasted_photo"])),
        true_scale=float(true) if isinstance(true := form.get("true_scale"), int | float) else None,
        job=source.job,
        # Prototype (true size by the body): with people in the scene, this picture's person
        # sets the product's true size (the camera may have moved since the starting picture).
        measure_person=partial(body_measure.person_scale, source.job)
        if form.get("in_scene")
        else None,
        mm=product_mm(source.job),
    )
    if isinstance(found, str):
        return found
    file, matrix, how, sizing = found
    box = new_place.box_in_frame(product_cut_out.open_mask(str(form["body_mask"])), matrix)
    return file, {
        "body_box": box,
        "matrix": [[float(v) for v in row] for row in matrix],
        "body_mask": form["body_mask"],
        "pasted_photo": form["pasted_photo"],
        "found": how,
        # Prototype (true size): kept so every later picture is brought to the same size.
        "true_scale": form.get("true_scale"),
        "warp": sizing.warp,
        "sized": sizing.said,
        # Prototype (relight): what the relight did, in plain words.
        "relit": sizing.relit,
    }


def pasted_fact(number: object, error: object = None) -> str:
    """The told fact after the real product was pasted by code."""
    off = f", lined up to {error} px" if error is not None else ""
    photo = f"library photo {number}" if number is not None else "the shop photo"
    return (
        f"The product in this picture is {photo}'s own pixels, pasted by code "
        f"over the picture model's copy, where the model drew it{off}. Its shape and details "
        "are the photo's, not redrawn."
    )


def held(ruling: dict[str, object]) -> dict[str, object]:
    """Prototype: a check of a picture whose product is pasted real pixels does not fail it
    for the product looking unlike its photos; the check's words on it are kept."""
    answers = ruling.get("answers")
    if not isinstance(answers, dict) or not isinstance(answers.get("product_same"), dict):
        return ruling
    same = answers["product_same"]
    if same.get("passes"):
        return ruling
    answers = {
        **answers,
        "product_same": {
            "passes": True,
            "says": "Passed by code: the product is the shop photo's own pixels pasted over "
            f"the model's copy. The check had said: {same.get('says', '')}",
        },
    }
    others = [a for k, a in answers.items() if k != "product_same" and isinstance(a, dict)]
    status = "passed" if all(a.get("passes") for a in others) else ruling.get("status")
    return {**ruling, "answers": answers, "status": status}


def measured(form: dict[str, object]) -> dict[str, object]:
    """The ruling keys that say how tall the pasted real product is in the frame."""
    box = form.get("body_box")
    if not isinstance(box, list | tuple) or len(box) != 4:
        return {}
    return {
        "real_product": True,
        "product_height_px": int(box[3]) - int(box[1]),
        "picture_height_px": FRAME_HEIGHT,
    }
