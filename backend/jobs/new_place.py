"""New place: a shop photo's real product in a scene the picture model draws (spec #1640 part 2).

The product is cut out of its photo by the cut-out model (`jobs.product_cut_out`) and laid in
the tall frame on grey; the picture model draws the scene around it, people too when asked,
while keeping it where it is. Code then finds the model's copy of the product (near where it
was laid, then by matching points over the whole frame, then by its look at many sizes) and
pastes the photo's own pixels of the product's solid body over that copy, shifted toward the
copy's light so the room's warmth and soft shadows stay on it.

Four steps plug into this flow at one place each, as **seams**, each in its own module with a
default that does nothing (part 2.11): A `paste_not_lined_up` (the copy didn't line up), S
`paste_over_copy` (the stand-in), B `paste_size` (true size) and C `paste_relight` (light).
Every branch ends in a saved picture, at worst the drawing as the model drew it, with the
reason in words; a seam that raises never loses the picture.
"""

import dataclasses
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial

import cv2
import numpy as np
import PIL.Image
from django.conf import settings

from chat.models import Message
from gateway.gateway import edit_picture
from jobs.models import Job

from . import (
    copy_finder,
    hand_front,
    notices,
    paste_not_lined_up,
    paste_over_copy,
    paste_relight,
    paste_size,
    product_cut_out,
)
from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .real_paste import (
    Fit,
    Floats,
    Locate,
    MeasurePerson,
    PasteAgain,
    Pixels,
    as_picture,
    at,
    bgr,
    box_in_frame,
    floats,
    known_box,
    pasted,
    rows,
    scale_of,
)
from .real_photo import PixelsNotPasted, opened_or_raise, save_picture

logger = logging.getLogger(__name__)

PURPOSE = "new_place_real_photo"
CUT_OUT_PROMPT = (
    "Image 1 is a tall frame with a real product cut out of its photo and placed on grey. Keep "
    "the product exactly as it is: do not move, turn, resize or redraw it; keep every detail, "
    "every printed word, every colour and every reflection. Replace all of the grey with the "
    "scene below, so the whole frame reads as one real photograph taken in that place and "
    "light, with the product resting, worn, held or in use naturally in it and casting a soft "
    "shadow where it touches something. Where the product reaches the frame's edge it carries "
    "on past the edge. Where the product's outline ends in a straight cut inside the frame, its "
    "photo cut it off there: draw the rest of the product past that cut in the same look, or "
    "hide the cut behind a hand or object the scene has. A chain, cord or strap joins the "
    "product exactly as the cut-out shows: continue it from its ends in the same thickness and "
    "look, the way the scene needs it (around a neck, over a surface), and add no ring, loop or "
    "connector the cut-out doesn't show. {cover} No text and no second product."
)
# What may be in front of the product (spec #1688 part 7.1): in a scene with no people only
# what the scene lays on it; with people, a hand that holds it at its edges.
UNCOVERED = (
    "Things the scene lays on the product may lie on it; nothing else covers any part of it."
)
HELD = (
    "When the scene has a hand holding or using the product, draw the hand gripping it at its "
    "edges, fingers in front of the product only where they grip it, the rest of the product "
    "left uncovered."
)
NO_PEOPLE = " No people and no hands."
# With people in the scene and the product's size known, so they are drawn to scale.
REAL_SIZE = (
    " The product is about {mm:g} mm at its longest; draw any person, hand or face at the real "
    "size that goes with it."
)
GREY = (128, 128, 128)
# How a picture's product was found when the model's copy was covered and the real product
# pasted over it (seam S).
STAND_IN = "pasted over the picture model's copy as a stand-in"
# The step's name a fresh paste's relight notice gives.
STARTING_PICTURE = "starting picture"
# Lining up: the sizes tried, how far the copy may have slid (pixels), and how much smaller the
# coarse search runs.
SIZES = np.arange(0.80, 1.41, 0.02)
SLIDE = round(FRAME_WIDTH * 0.08)
COARSE = 3
# SIFT points are matched only this near (pixels) the coarse place; a fit point is kept within
# this many pixels.
NEAR = 14
FIT_THRESHOLD = 2.5
MOST_SIFT_POINTS = 40000
SIFT_CONTRAST = 0.015
# A photo point and a drawing point further apart than this (SIFT descriptor distance) differ.
MOST_DESCRIPTOR_DISTANCE = 300
LEAST_POINTS = 12
# The largest line-up error: this many pixels, or this share of the body's height in the frame
# when that is more.
MOST_ERROR = 3.0
ERROR_SHARE = 0.01
# A product laid smaller than this share of its photo's size is lined up again on an enlarged
# cut of the drawing around it, so the matching finds enough points on it.
SMALL_SCALE = 0.5
MOST_ENLARGE = 4.0
# Matching points anywhere in the frame: a match counts when its best scene point is clearly
# closer than the second best (Lowe's ratio), and the fit allows this many pixels off.
RATIO = 0.8
ANYWHERE_THRESHOLD = 10.0
# The look search over the whole frame tries the product at these sizes of where it was laid.
ANYWHERE_SIZES = np.arange(0.6, 1.5, 0.02)
# A shop photo that lines up badly as it is is lined up again on smaller copies of it (spec
# #1688 part 7.2): at twice, once and half the size it is laid at, and at COPY_SIDE px on its
# longest side (a 3000 px photo's 3 pouch shots lined up at 0.9 to 2.9 px on copies of about
# 500 to 1080 px, Dec 14 2026). A copy this near the photo's own size, or smaller than
# LEAST_COPY_SIDE, is not tried.
COPY_SIDE = 500
LEAST_COPY_FACTOR = 0.95
LEAST_COPY_SIDE = 64
# A line-up that lays the product under this share of the laid size has collapsed (a few
# matches close together map everything to one point and pass the error limit).
LEAST_FIT_SHARE = 0.25
# The result says so when the drawing was kept over more than this share of the product.
NOTED_DRAWN_SHARE = 0.03


@dataclass(frozen=True)
class Placed:
    """Where the photo sits on the canvas, in frame pixels."""

    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True)
class NewPlace:
    """The starting picture and how it was made. `lined_up` False: the picture model's picture
    was kept as drawn, so the product in it is the model's copy, and `note` says why. `shift_x`,
    `shift_y` (frame pixels) and `scale` say where the copy sat against where the photo was laid;
    `error` is the line-up's median error in pixels and `points` the matches it rests on.
    `drawn_share`: the share of the product where the drawing was kept because it differed
    widely from the photo (said in `note` when large).

    When the real product was pasted: `matrix` lays the photo's pixels where it was pasted
    (after any resize), `body_mask` is the pasted body's mask (a file key), `photo` the photo
    pasted, `body_box` the body's box in the frame (left, top, right, bottom) and `found` how
    its copy was found. `loose`: what was off and what was covered (seams A and S). Size (seam
    B): `pasted_scale` is the pasted size against the laid size, `warp` the smooth resize
    (centre x, centre y, scale, inner and outer radius), `sized` what was done in words,
    `true_scale` the photo-to-frame scale at the product's true size, and `person` the person
    measure's record. `relit`: what the relight did (seam C)."""

    file: str
    prompt: str
    placed: Placed
    lined_up: bool
    shift_x: float = 0.0
    shift_y: float = 0.0
    scale: float = 1.0
    error: float | None = None
    points: int = 0
    drawn_share: float = 0.0
    note: str = ""
    matrix: tuple[tuple[float, ...], ...] | None = None
    body_mask: str = ""
    photo: str = ""
    body_box: tuple[int, int, int, int] | None = None
    found: str = ""
    loose: str = ""
    pasted_scale: float = 1.0
    warp: tuple[float, ...] | None = None
    sized: str = ""
    true_scale: float | None = None
    person: dict[str, object] | None = None
    relit: str = ""


@dataclass(frozen=True)
class Repasted:
    """The real product pasted again into a picture made from a pasted one: the saved file,
    photo pixels to frame pixels where it was pasted, the pasted body's mask (a file key) and
    its box in the frame, how the copy was found, and what was done about size and light."""

    file: str
    matrix: Floats
    body_mask: str
    body_box: tuple[int, int, int, int]
    found: str
    warp: tuple[float, ...] | None = None
    sized: str = ""
    relit: str = ""


def placement(size: tuple[int, int], share: float, centre_y: int, centre_x: int = 50) -> Placed:
    """A photo of `size` laid `share` of the frame's width wide, its middle at `centre_x`
    percent of the frame's width and `centre_y` percent of its height. Up to the frame's width
    it is kept inside the frame (as tall as the frame at most). Wider (a part view of a big
    product, spec #1688 part 6.3) it overflows the frame where the middles put it: the frame
    shows only part of the product."""
    width = max(1, round(FRAME_WIDTH * share))
    height = max(1, round(size[1] * width / size[0]))
    if share > 1.0:
        left = round(FRAME_WIDTH * centre_x / 100 - width / 2)
        top = round(FRAME_HEIGHT * centre_y / 100 - height / 2)
        return Placed(left, top, width, height)
    if height > FRAME_HEIGHT:
        height = FRAME_HEIGHT
        width = max(1, round(size[0] * height / size[1]))
    left = round(FRAME_WIDTH * min(max(centre_x, 0), 100) / 100 - width / 2)
    top = round(FRAME_HEIGHT * min(max(centre_y, 0), 100) / 100 - height / 2)
    return Placed(
        min(max(left, 0), FRAME_WIDTH - width),
        min(max(top, 0), FRAME_HEIGHT - height),
        width,
        height,
    )


def request(
    place_and_light: str,
    *,
    people: Sequence[tuple[str, str]] = (),
    no_people: bool = True,
    scale: str | None = None,
    mm: float | None = None,
) -> str:
    """What the picture model is asked: keep the laid product, draw the scene around it; no
    people, or people drawn to the `scale` sentence or the product's real size `mm`; each cast
    or matched picture's line."""
    if no_people:
        size = NO_PEOPLE
    elif scale:
        size = scale
    elif mm is not None and mm > 0:
        size = REAL_SIZE.format(mm=round(float(mm), 1))
    else:
        size = ""
    lines = "".join(f" Image {number}: {line}" for number, (_, line) in enumerate(people, start=2))
    cover = UNCOVERED if no_people else HELD
    return (
        CUT_OUT_PROMPT.format(cover=cover)
        + size
        + lines
        + "\nScene: "
        + " ".join(place_and_light.split())
    )


def make(
    job: Job | None,
    photo: str,
    place_and_light: str,
    share: float,
    centre_y: int,
    *,
    centre_x: int = 50,
    people: Sequence[tuple[str, str]] = (),
    no_people: bool = True,
    scale: str | None = None,
    true_size: bool = False,
    locate: Locate | None = None,
    measure_person: MeasurePerson | None = None,
    mm: float | None = None,
    drawn_before: str | None = None,
    before_drawing: Callable[[str], None] | None = None,
    on_drawing: Callable[[], None] | None = None,
    checkpoint_key: str | None = None,
    scene_number: int | None = None,
) -> NewPlace:
    """The product of the photo at `photo`, cut out by the cut-out model, in a drawn
    `place_and_light`, laid as `placement` says. `people` are (picture key, line) of the cast
    or matched scenes the picture shows, sent after the frame; `no_people` asks for none, else
    the `scale` sentence (the frame's real scale) or the product's real size `mm` is told.
    `true_size`: the photo was laid at the product's true size. `locate` boxes the model's copy
    when nothing else finds it (by default the copy finder, for an ad). `measure_person` (with
    `mm`) measures the person in the picture for its size. `drawn_before` reuses a picture the
    model drew for this call before. `before_drawing` is given the request just before the
    paid call and `on_drawing` called as it starts; the result is saved once under
    `checkpoint_key` when one is given. What lies on the product in the drawing is kept, and
    a drawn hand that comes to it is redrawn to grip the real product (spec #1688 parts 8 and 17);
    `scene_number` names the scene in what is recorded about that."""
    if locate is None and job is not None:
        locate = partial(copy_finder.locate, job, photo)
    picture = opened_or_raise(photo, PixelsNotPasted, "the photo file")
    placed = placement(picture.size, share, centre_y, centre_x)
    soft, body = product_cut_out.body_of(photo)
    prompt = request(place_and_light, people=people, no_people=no_people, scale=scale, mm=mm)
    key = drawn_before
    if key is None:
        canvas_file = save_picture(
            _canvas(photo, picture, soft, body, placed), "new-place-canvas.png"
        )
        if before_drawing is not None:
            before_drawing(prompt)
        if on_drawing is not None:
            on_drawing()
        key = edit_picture(
            job=job,
            purpose=PURPOSE,
            prompt=prompt,
            pictures=[canvas_file, *(each for each, _ in people)],
            keep_shape=True,
        )
    drawn = opened_or_raise(key, PixelsNotPasted, "the drawn picture")
    drawn = drawn.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    record = partial(NewPlace, prompt=prompt, placed=placed)
    said_scene = f"Scene {scene_number}: " if scene_number is not None else ""
    looked = _on_product(job, drawn, body, placed, picture.size, photo, no_people, scene_number)
    trail = list(looked.trail)

    def relit_kept(
        pixels: Pixels, solid: Pixels, matrix: Floats, covered: Floats | None
    ) -> tuple[Pixels, str]:
        out, relit = _relit(job, pixels, solid, matrix, STARTING_PICTURE, covered)
        trail.append(
            "relit" if relit == paste_relight.RELIT else f"relight not kept: {relit or 'off'}"
        )
        return out, relit

    def save(pixels: Pixels, matrix: Floats | None = None, solid: Pixels | None = None) -> str:
        """The pasted picture saved, after the hand fix where a drawn hand comes to the
        product and code holds one matrix for it, else with the drawing put back where
        something lies on the product (spec #1688 parts 8.4, 17.4)."""
        if looked.near_hand and (matrix is None or solid is None):
            trail.append("hand fix not run: the product was resized after the line-up")
        elif looked.near_hand and matrix is not None and solid is not None:
            fix = _unless_paused(
                job,
                "hand fix",
                partial(
                    hand_front.fix_hand,
                    job,
                    pixels,
                    own,
                    solid,
                    matrix,
                    photo,
                    place_and_light,
                    trail,
                ),
            )
            if isinstance(fix, hand_front.HandFix):
                trail.append(
                    f"hand fix ran: lined up again {fix.error:.1f} px in {fix.seconds:.0f} s"
                )
                return saved(fix.pixels)
            trail.append(f"hand fix fell back: {fix}")
            if job is not None:
                notices.post_notice(
                    job,
                    notices.HAND_FIX_NOT_KEPT,
                    f"{said_scene}The hand fix wasn't kept, the pasted picture was: {fix}",
                    Message.Level.INFO,
                    scene=scene_number,
                )
        if looked.hands.any():
            place = (
                looked.near
                if matrix is None or solid is None
                else np.asarray(
                    cv2.warpAffine(
                        solid, np.asarray(matrix, np.float32), (FRAME_WIDTH, FRAME_HEIGHT)
                    ),
                    np.uint8,
                )
            )
            on_top = np.where(place > 127, looked.hands, 0).astype(np.uint8)
            if on_top.any():
                pixels = hand_front.put_back(pixels, bgr(drawn), on_top)
                trail.append(
                    "drawing put back where something lies on the product "
                    f"({int((on_top > 0).sum())} px)"
                )
        return saved(pixels)

    def saved(pixels: Pixels) -> str:
        file = save_picture(as_picture(pixels), "new-place.png", checkpoint_key=checkpoint_key)
        logger.info("Paste steps: %s", "; ".join([*trail, f"final {file}"]))
        return file

    def as_drawn(note: str, error: float | None = None, points: int = 0) -> NewPlace:
        file = save_picture(drawn, "new-place-drawn.png", checkpoint_key=checkpoint_key)
        return record(file=file, lined_up=False, error=error, points=points, note=note)

    if not body.any():
        return as_drawn("no product found in the photo")
    own = bgr(picture)
    scene = bgr(drawn)
    start = floats(
        [
            [placed.width / own.shape[1], 0, placed.left],
            [0, placed.height / own.shape[0], placed.top],
        ]
    )
    laid = scale_of(start)

    def stand_in(
        why: str,
        *,
        finder: Locate | None,
        person: MeasurePerson | None,
        true_scale: float | None,
        by_person: bool,
    ) -> NewPlace | str:
        """The stand-in (seam S) relit and saved as the result, or its reason."""
        made = _guarded(
            job,
            "stand-in paste",
            partial(
                paste_over_copy.paste_over_copy,
                photo_key=photo,
                photo=own,
                soft=soft,
                body=body,
                scene=scene,
                drawing=key,
                why=why,
                locate=finder,
                measure_person=person,
                mm=mm,
                true_scale=true_scale,
                by_person=by_person,
            ),
        )
        if isinstance(made, str):
            return made
        out, relit = relit_kept(made.picture, made.solid, made.matrix, made.covered)
        done = scale_of(made.matrix)
        return record(
            file=save(out, made.matrix, made.solid),
            lined_up=True,
            scale=done / laid,
            matrix=rows(made.matrix),
            body_mask=product_cut_out.save_mask(made.solid, "new-place-body.png"),
            photo=photo,
            body_box=box_in_frame(made.solid, made.matrix),
            found=f"{STAND_IN}, after: {why}",
            loose=made.loose,
            pasted_scale=done / laid,
            true_scale=done if made.true_size else None,
            relit=relit,
        )

    found, how = find_copy(own, body, scene, start)
    if not isinstance(found, str):
        found = _not_collapsed(found, start)
    paste_again: PasteAgain = partial(_tight_again, own, body)
    loose = ""
    drawn_share = 0.0
    if isinstance(found, str) or found.error > most_error(body, found.matrix):
        too_loose = None if isinstance(found, str) else found
        why = found if isinstance(found, str) else f"line-up error {found.error:.1f} px"
        made = _guarded(
            job,
            "loose paste",
            partial(
                paste_not_lined_up.paste_not_lined_up,
                photo=own,
                body=body,
                scene=scene,
                start=start,
                too_loose=too_loose,
                why=why,
                locate=locate,
                drawing=key,
            ),
        )
        if isinstance(made, str):
            why = _joined(why, made)
            instead = stand_in(
                why,
                finder=locate,
                person=measure_person,
                true_scale=laid if true_size else None,
                by_person=False,
            )
            if isinstance(instead, NewPlace):
                return instead
            error = None if too_loose is None else too_loose.error
            points = 0 if too_loose is None else too_loose.points
            return as_drawn(_joined(why, instead), error, points)
        out, fit, how, loose = made.picture, made.fit, made.found, made.loose
        paste_again = made.paste_again
    else:
        fit = found
        out, drawn_share = pasted(own, body, scene, fit.matrix, whole=True)
    matrix: Floats = fit.matrix
    sizing = _guarded(
        job,
        "size step",
        partial(
            paste_size.to_true_size,
            photo=own,
            soft=soft,
            body=body,
            scene=scene,
            pasted=out,
            matrix=matrix,
            paste_again=paste_again,
            laid=laid,
            true_size=true_size,
            measure_person=measure_person,
            mm=mm,
            later=False,
            true_scale=None,
            drawing=key,
        ),
    )
    if isinstance(sizing, str):
        sizing = paste_size.Unchanged(true_scale=laid if true_size else None)
    warp: tuple[float, ...] | None = None
    if isinstance(sizing, paste_size.CannotResize):
        instead = stand_in(
            sizing.said,
            finder=known_box(body, matrix),
            person=None,
            true_scale=sizing.true_scale,
            by_person=sizing.by_person,
        )
        if isinstance(instead, NewPlace):
            return dataclasses.replace(instead, person=sizing.person)
    elif isinstance(sizing, paste_size.Resized):
        out, matrix, warp = sizing.picture, sizing.matrix, sizing.warp
    out, relit = relit_kept(out, body, matrix, None)
    middle = floats([own.shape[1] / 2, own.shape[0] / 2])
    shift = at(fit.matrix, middle) - at(start, middle)
    note = ""
    if drawn_share > NOTED_DRAWN_SHARE:
        note = f"{drawn_share:.0%} of the product kept the picture model's copy"
    return record(
        file=save(out, matrix if warp is None else None, body),
        lined_up=True,
        shift_x=float(shift[0]),
        shift_y=float(shift[1]),
        scale=scale_of(fit.matrix) / laid,
        error=fit.error,
        points=fit.points,
        drawn_share=drawn_share,
        note=note,
        matrix=rows(matrix),
        body_mask=product_cut_out.save_mask(body, "new-place-body.png"),
        photo=photo,
        body_box=box_in_frame(body, matrix),
        found=how,
        loose=loose,
        pasted_scale=scale_of(matrix) / laid,
        warp=warp,
        sized=sizing.said,
        true_scale=sizing.true_scale,
        person=sizing.person,
        relit=relit,
    )


def find_and_paste(
    photo_key: str,
    body_key: str,
    scene_key: str,
    near: Floats,
    *,
    name: str,
    locate: Locate | None = None,
    true_scale: float | None = None,
    job: Job | None = None,
    measure_person: MeasurePerson | None = None,
    mm: float | None = None,
) -> Repasted | str:
    """In a picture the model made from a pasted one (an edit, an end picture, at
    `scene_key`), find its copy of the product body (`body_key`, of the photo at `photo_key`)
    near `near` (the matrix the product had in the picture it was made from), else over the
    whole frame, and paste the real pixels over it, saved as `name`; or why not (the caller
    then keeps the model's drawing). The same flow as `make`, its seams included: `true_scale`
    is the true size of the picture it was made from, `measure_person` (with `mm`) measures
    this picture's own person, `locate` boxes the copy when nothing else finds it (by default
    the copy finder, for an ad)."""
    if locate is None and job is not None:
        locate = partial(copy_finder.locate, job, photo_key)
    try:
        own = bgr(opened_or_raise(photo_key, PixelsNotPasted, "the photo file"))
        drawn = opened_or_raise(scene_key, PixelsNotPasted, "the picture")
        body = product_cut_out.open_mask(body_key)
    except PixelsNotPasted, OSError:
        return "a file could not be opened"
    try:
        soft, _ = product_cut_out.body_of(photo_key)
    except Exception as error:  # The model's drawing is kept, with the reason.
        logger.exception("The photo's cut-out failed")
        return f"the photo's product could not be cut out ({type(error).__name__})"
    scene = bgr(drawn.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS))

    def kept(
        out: Pixels,
        matrix: Floats,
        solid: Pixels,
        found: str,
        covered: Floats | None,
        *,
        warp: tuple[float, ...] | None = None,
        sized: str = "",
    ) -> Repasted:
        out, relit = _relit(job, out, solid, matrix, name, covered)
        return Repasted(
            file=save_picture(as_picture(out), name),
            matrix=matrix,
            body_mask=product_cut_out.save_mask(solid, "repasted-body.png"),
            body_box=box_in_frame(solid, matrix),
            found=found,
            warp=warp,
            sized=sized,
            relit=relit,
        )

    def stand_in(
        why: str,
        *,
        finder: Locate | None,
        person: MeasurePerson | None,
        scale: float | None,
        by_person: bool,
    ) -> Repasted | str:
        made = _guarded(
            job,
            "stand-in paste",
            partial(
                paste_over_copy.paste_over_copy,
                photo_key=photo_key,
                photo=own,
                soft=soft,
                body=body,
                scene=scene,
                drawing=scene_key,
                why=why,
                locate=finder,
                measure_person=person,
                mm=mm,
                true_scale=scale,
                by_person=by_person,
            ),
        )
        if isinstance(made, str):
            return made
        # The size came from the picture this one was made from, however that was set.
        said = made.loose.replace(
            "true size by the frame", "the true size of the picture it was made from"
        )
        return kept(
            made.picture,
            made.matrix,
            made.solid,
            f"{STAND_IN}, after: {why}",
            made.covered,
            sized=said,
        )

    found, how = find_copy(own, body, scene, near)
    if not isinstance(found, str):
        found = _not_collapsed(found, near)
    paste_again: PasteAgain = partial(_tight_again, own, body)
    if isinstance(found, str) or found.error > most_error(body, found.matrix):
        why = found if isinstance(found, str) else f"line-up error {found.error:.1f} px"
        made = _guarded(
            job,
            "loose paste",
            partial(
                paste_not_lined_up.paste_not_lined_up,
                photo=own,
                body=body,
                scene=scene,
                start=near,
                too_loose=None if isinstance(found, str) else found,
                why=why,
                locate=locate,
                drawing=scene_key,
            ),
        )
        if isinstance(made, str):
            why = _joined(why, made)
            instead = stand_in(
                why, finder=locate, person=measure_person, scale=true_scale, by_person=False
            )
            return instead if isinstance(instead, Repasted) else _joined(why, instead)
        out, matrix, how, paste_again = made.picture, made.fit.matrix, made.found, made.paste_again
    else:
        matrix = found.matrix
        out, _ = pasted(own, body, scene, matrix, whole=True)
    sizing = _guarded(
        job,
        "size step",
        partial(
            paste_size.to_true_size,
            photo=own,
            soft=soft,
            body=body,
            scene=scene,
            pasted=out,
            matrix=matrix,
            paste_again=paste_again,
            laid=scale_of(near),
            true_size=False,
            measure_person=measure_person,
            mm=mm,
            later=True,
            true_scale=true_scale,
            drawing=scene_key,
        ),
    )
    if isinstance(sizing, str):
        sizing = paste_size.Unchanged(true_scale=true_scale)
    warp: tuple[float, ...] | None = None
    if isinstance(sizing, paste_size.CannotResize):
        instead = stand_in(
            sizing.said,
            finder=known_box(body, matrix),
            person=None,
            scale=sizing.true_scale,
            by_person=sizing.by_person,
        )
        if isinstance(instead, Repasted):
            return instead
    elif isinstance(sizing, paste_size.Resized):
        out, matrix, warp = sizing.picture, sizing.matrix, sizing.warp
    return kept(out, matrix, body, how, None, warp=warp, sized=sizing.said)


def paste_again(
    photo_key: str, body_key: str, scene_key: str, matrix: Floats, *, name: str
) -> tuple[str, float] | None:
    """The photo's product body pasted over the picture at `scene_key` where `matrix` lays it
    (a closer cut of a pasted picture): the new picture's key and the share of the product where
    the picture was kept. None when a file can't be opened."""
    try:
        own = bgr(opened_or_raise(photo_key, PixelsNotPasted, "the photo file"))
        scene = bgr(opened_or_raise(scene_key, PixelsNotPasted, "the picture"))
        body = product_cut_out.open_mask(body_key)
    except PixelsNotPasted, OSError:
        return None
    out, share = pasted(own, body, scene, matrix, whole=True)
    return save_picture(as_picture(out), name), share


def most_error(body: Pixels, matrix: Floats) -> float:
    """The largest line-up error a paste of `body` at `matrix` may have: MOST_ERROR, or
    ERROR_SHARE of the body's height in the frame when that is more."""
    _, top, _, bottom = box_in_frame(body, matrix)
    return max(MOST_ERROR, ERROR_SHARE * (bottom - top))


def find_copy(
    photo: Pixels,
    body: Pixels,
    scene: Pixels,
    start: Floats,
    *,
    inner: Callable[[Pixels, Pixels, Pixels, Floats], tuple[Fit | str, str]] | None = None,
) -> tuple[Fit | str, str]:
    """`find_copy_at` (`inner`) on the photo as it is; when that finds no line-up within
    `most_error`, again on copies of the photo near the size it is laid at (spec #1688 part
    7.2): a photo much bigger than the frame shows it (a 3000 px shop photo laid 1080 px wide)
    holds fine detail the drawing never got, and its matches disagree. The best fit is brought
    back to the photo's own pixels, so the full-size pixels are pasted."""
    inner = inner or find_copy_at
    found, how = inner(photo, body, scene, start)
    if not isinstance(found, str) and found.error <= most_error(body, found.matrix):
        return found, how
    best: tuple[float, Fit, str] | None = None
    if not isinstance(found, str):
        best = (found.error / most_error(body, found.matrix), found, how)
    height, width = photo.shape[:2]
    longest = max(height, width)
    laid = scale_of(start)
    factors = sorted(
        {round(f, 3) for f in (2 * laid, laid, laid / 2, COPY_SIDE / longest)}, reverse=True
    )
    for factor in factors:
        if factor >= LEAST_COPY_FACTOR or factor * longest < LEAST_COPY_SIDE:
            continue
        size = (max(8, round(width * factor)), max(8, round(height * factor)))
        sx, sy = size[0] / width, size[1] / height
        small = np.asarray(cv2.resize(photo, size, interpolation=cv2.INTER_AREA), np.uint8)
        small_body = np.asarray(
            (cv2.resize(body, size, interpolation=cv2.INTER_AREA) > 127) * 255, np.uint8
        )
        small_start = start.copy()
        small_start[:, 0] /= sx
        small_start[:, 1] /= sy
        got, got_how = inner(small, small_body, scene, floats(small_start))
        if isinstance(got, str) or isinstance(_not_collapsed(got, small_start), str):
            continue
        matrix = got.matrix.copy()
        matrix[:, 0] *= sx
        matrix[:, 1] *= sy
        fit = Fit(floats(matrix), got.error, got.points)
        share = fit.error / most_error(body, fit.matrix)
        if best is None or share < best[0]:
            best = (share, fit, f"{got_how}, on a {size[0]} px copy of the photo")
    if best is None:
        return found, how
    return best[1], best[2]


def find_copy_at(
    photo: Pixels, body: Pixels, scene: Pixels, start: Floats
) -> tuple[Fit | str, str]:
    """Where the drawing's copy of the product body lies, and how it was found: lined up near
    where `start` lays it first; if that fails, matched by points over the whole frame, then
    searched by its look over it at many sizes, each lined up again from there. When nothing
    is found, why, and "not found"."""
    found = _closer_line_up(photo, body, scene, start)
    if not isinstance(found, str):
        return found, "near where it was laid"
    first = found
    matched = _matched_anywhere(photo, body, scene)
    if matched is not None:
        again = _closer_line_up(photo, body, scene, matched)
        if not isinstance(again, str):
            return again, f"by matching points over the whole frame, after: {first}"
    ys, xs = np.nonzero(body)
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
    part = cv2.cvtColor(photo[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    part_mask = body[y0:y1, x0:x1]
    best_score, best = -1.0, None
    for size in ANYWHERE_SIZES:
        scale = float(start[0, 0]) * size
        width, height = max(8, round((x1 - x0) * scale)), max(8, round((y1 - y0) * scale))
        if height >= gray.shape[0] or width >= gray.shape[1]:
            continue
        template = cv2.resize(part, (width, height), interpolation=cv2.INTER_AREA)
        template_mask = cv2.resize(part_mask, (width, height), interpolation=cv2.INTER_AREA)
        if template.std() < 1:
            continue
        scores = cv2.matchTemplate(gray, template, cv2.TM_CCORR_NORMED, mask=template_mask)
        scores[~np.isfinite(scores)] = -1
        _, score, _, where = cv2.minMaxLoc(scores)
        if score > best_score:
            best_score = score
            best = floats([[scale, 0, where[0] - scale * x0], [0, scale, where[1] - scale * y0]])
    if best is None:
        return first, "not found"
    again = _closer_line_up(photo, body, scene, best)
    if isinstance(again, str):
        return f"{first}; over the whole frame: {again}", "not found"
    return again, f"over the whole frame (score {best_score:.3f}), after: {first}"


def _canvas(
    key: str, picture: PIL.Image.Image, soft: Pixels, body: Pixels, placed: Placed
) -> PIL.Image.Image:
    """The grey frame with the product laid where `placed` says: its body and its own strand
    ends (`laying_mask`), the photo's background taken out of the thin laid parts."""
    canvas = PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), GREY)
    lay = product_cut_out.laying_mask(key, soft, body)
    clean = PIL.Image.fromarray(
        product_cut_out.without_fringe(np.asarray(picture.convert("RGB")), lay, body)
    )
    size = (placed.width, placed.height)
    alpha = PIL.Image.fromarray(lay, mode="L").resize(size, PIL.Image.Resampling.LANCZOS)
    canvas.paste(clean.resize(size, PIL.Image.Resampling.LANCZOS), (placed.left, placed.top), alpha)
    return canvas


def _tight_again(photo: Pixels, body: Pixels, scene: Pixels, matrix: Floats) -> Pixels:
    """The tight paste at another matrix (how a tight paste is pasted again)."""
    return pasted(photo, body, scene, matrix, whole=True)[0]


def _joined(why: str, reason: str) -> str:
    return f"{why}; {reason}" if reason else why


def _failed(job: Job | None, step: str, error: Exception) -> str:
    """A seam that raised: logged, recorded, and said as a reason naming the error's type."""
    logger.exception("The paste's %s failed", step)
    if job is not None:
        notices.post_notice(
            job,
            notices.NEW_PLACE_STEP_FAILED,
            f"Pasting the real product: the {step} failed ({type(error).__name__}: {error}); "
            "the picture was kept as it was before that step.",
            Message.Level.PROBLEM,
        )
    return f"the {step} failed ({type(error).__name__})"


def _guarded[T](job: Job | None, step: str, seam: Callable[[], T]) -> T | str:
    """What the seam gives, or a reason naming the error it raised: a seam never loses the
    picture."""
    try:
        return seam()
    except Exception as error:  # A seam never loses the picture.
        return _failed(job, step, error)


@dataclass(frozen=True)
class _OnProduct:
    """What the drawing has on the product before the paste: `near`, the body laid where the
    photo was laid (0/255, frame pixels); `hands`, whatever lies on it or is held in front of it
    (0/255, the name is historical), not yet cut to where the product ends up; `near_hand`,
    whether a drawn hand comes to it; and the log's words."""

    near: Pixels
    hands: Pixels
    near_hand: bool
    trail: tuple[str, ...]


def _on_product(
    job: Job | None,
    drawn: PIL.Image.Image,
    body: Pixels,
    placed: Placed,
    photo_size: tuple[int, int],
    photo: str,
    no_people: bool,
    scene_number: int | None,
) -> _OnProduct:
    """Before the paste (spec #1688 part 17.3): what the vision model names on the product in
    the drawing, traced, and in a scene with people a drawn hand that comes to it. Not looked
    for with no fal key; a look that fails is taken as nothing there and recorded once."""
    laid_at = floats(
        [
            [placed.width / photo_size[0], 0, placed.left],
            [0, placed.height / photo_size[1], placed.top],
        ]
    )
    near = np.asarray(cv2.warpAffine(body, laid_at, (FRAME_WIDTH, FRAME_HEIGHT)), np.uint8)
    nothing = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.uint8)
    if not settings.FAL_KEY or not body.any():
        return _OnProduct(near, nothing, False, ())
    scene = bgr(drawn)
    seen: dict[str, Pixels] = {}
    trail: list[str] = []

    def named() -> Pixels:
        names = hand_front.named_on_product(job, photo, scene)
        trail.append(hand_front.said_named(names))
        return hand_front.things_mask(job, scene, names, seen)

    hands, failed = _looked(job, scene_number, named)
    hands = nothing if hands is None else hands
    if no_people:
        return _OnProduct(near, hands, False, tuple(trail))
    # A failure is said once: a second one here is only logged.
    hand, _ = _looked(
        job,
        scene_number,
        partial(hand_front.hand_at_product, job, scene, near, seen),
        say=not failed,
    )
    if hand is None:
        return _OnProduct(near, hands, False, (*trail, "no drawn hand at the product"))
    grown = np.asarray(cv2.dilate(hand, np.ones((hand_front.GROW,) * 2, np.uint8)), np.uint8)
    return _OnProduct(
        near, np.maximum(hands, grown), True, (*trail, "a drawn hand comes to the product")
    )


def _looked(
    job: Job | None,
    scene_number: int | None,
    look: Callable[[], Pixels | None],
    *,
    say: bool = True,
) -> tuple[Pixels | None, bool]:
    """What `look` finds, and False; (None, True), recorded (unless not `say`), when it
    fails."""
    from agents.pause import StoppedByPause

    said_scene = f"Scene {scene_number}: " if scene_number is not None else ""
    try:
        return look(), False
    except StoppedByPause:
        raise
    except Exception as error:  # A look never loses the picture.
        logger.exception("Looking for what lies on the pasted product failed")
        if job is not None and say:
            notices.post_notice(
                job,
                notices.ON_PRODUCT_NOT_SEEN,
                f"{said_scene}{'code' if said_scene else 'Code'} couldn't look for what lies on "
                f"the pasted product ({type(error).__name__}: {error}), so the paste went on as "
                "if nothing does.",
                Message.Level.PROBLEM,
                scene=scene_number,
            )
        return None, True


def _unless_paused[T](job: Job | None, step: str, seam: Callable[[], T]) -> T | str:
    """`_guarded`, but a pause or drop the gateway raised before a paid call stops the step."""
    from agents.pause import StoppedByPause

    try:
        return seam()
    except StoppedByPause:
        raise
    except Exception as error:  # A seam never loses the picture.
        return _failed(job, step, error)


def _relit(
    job: Job | None,
    picture: Pixels,
    solid: Pixels,
    matrix: Floats,
    what: str,
    covered: Floats | None,
) -> tuple[Pixels, str]:
    from agents.pause import StoppedByPause

    try:
        return paste_relight.relit_or_plain(
            job=job, picture=picture, solid=solid, matrix=matrix, what=what, covered=covered
        )
    except StoppedByPause:
        # The owner paused or dropped the ad during the relight: the step stops.
        raise
    except Exception as error:  # A seam never loses the picture.
        _failed(job, "relight", error)
        return picture, ""


def _not_collapsed(found: Fit, start: Floats) -> Fit | str:
    """`found`, or why it is no line-up: one that shrinks the product to (nearly) a point."""
    share = scale_of(found.matrix) / scale_of(start)
    if share < LEAST_FIT_SHARE:
        return f"the line-up shrank the product to {share:.2f} of the laid size"
    return found


def _closer_line_up(photo: Pixels, body: Pixels, scene: Pixels, start: Floats) -> Fit | str:
    """`_line_up`; for a product laid small, again on an enlarged cut of the drawing around
    where `start` lays it, the fit brought back to frame pixels."""
    found = _line_up(photo, body, scene, start)
    scale = scale_of(start)
    if not isinstance(found, str) or scale >= SMALL_SCALE:
        return found
    ys, xs = np.nonzero(body)
    corners = floats([[xs.min(), ys.min()], [xs.max() + 1, ys.max() + 1]])
    (left, top), (right, bottom) = corners @ start[:, :2].T + start[:, 2]
    side = 3 * max(right - left, bottom - top)
    middle_x, middle_y = (left + right) / 2, (top + bottom) / 2
    height, width = scene.shape[:2]
    x0, y0 = max(0, round(middle_x - side / 2)), max(0, round(middle_y - side / 2))
    x1, y1 = min(width, round(middle_x + side / 2)), min(height, round(middle_y + side / 2))
    if x1 - x0 < 16 or y1 - y0 < 16:
        return found
    times = min(MOST_ENLARGE, 1 / scale)
    cut = cv2.resize(scene[y0:y1, x0:x1], None, fx=times, fy=times, interpolation=cv2.INTER_CUBIC)
    to_cut = floats([[times, 0, -times * x0], [0, times, -times * y0]])
    start_cut = np.hstack(
        [to_cut[:, :2] @ start[:, :2], (to_cut[:, :2] @ start[:, 2] + to_cut[:, 2])[:, None]]
    )
    closer = _line_up(photo, body, np.ascontiguousarray(cut), floats(start_cut))
    if isinstance(closer, str):
        return f"{found}; enlarged: {closer}"
    back = floats(
        np.hstack([closer.matrix[:, :2] / times, (closer.matrix[:, 2] / times + [x0, y0])[:, None]])
    )
    return Fit(back, closer.error / times, closer.points)


def _matched_anywhere(photo: Pixels, body: Pixels, scene: Pixels) -> Floats | None:
    """A rough fit of the photo's product body anywhere in the drawing from matching points,
    with no guess of where it was laid; None when too few points agree."""
    sift = cv2.SIFT.create(nfeatures=MOST_SIFT_POINTS, contrastThreshold=SIFT_CONTRAST)
    photo_points, photo_descriptors = sift.detectAndCompute(
        cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY), cv2.dilate(body, np.ones((25, 25), np.uint8))
    )
    scene_points, scene_descriptors = sift.detectAndCompute(
        cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY), None
    )
    if photo_descriptors is None or scene_descriptors is None or len(scene_points) < 2:
        return None
    pairs = cv2.BFMatcher().knnMatch(photo_descriptors, scene_descriptors, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < RATIO * p[1].distance]
    if len(good) < LEAST_POINTS:
        return None
    sources = floats([photo_points[m.queryIdx].pt for m in good])
    targets = floats([scene_points[m.trainIdx].pt for m in good])
    matrix, inliers = cv2.estimateAffinePartial2D(
        sources,
        targets,
        method=cv2.RANSAC,
        ransacReprojThreshold=ANYWHERE_THRESHOLD,
        maxIters=20000,
        confidence=0.999,
    )
    if matrix is None or inliers is None or int(inliers.sum()) < LEAST_POINTS:
        return None
    return floats(matrix)


def _line_up(photo: Pixels, mask: Pixels, scene: Pixels, start: Floats) -> Fit | str:
    """Where the drawing's copy of the product lies near where `start` lays it, or why it can't
    be found."""
    coarse = _coarse_place(photo, mask, scene, start)
    if coarse is None:
        return "no copy of the product found in the drawing"
    sift = cv2.SIFT.create(nfeatures=MOST_SIFT_POINTS, contrastThreshold=SIFT_CONTRAST)
    photo_points, photo_descriptors = sift.detectAndCompute(
        cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY), cv2.dilate(mask, np.ones((25, 25), np.uint8))
    )
    scene_points, scene_descriptors = sift.detectAndCompute(
        cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY), None
    )
    if photo_descriptors is None or not photo_points:
        return "no matching points on the photo's product"
    if scene_descriptors is None or not scene_points:
        return "no matching points in the drawing"
    where = floats([point.pt for point in scene_points])
    sources: list[Sequence[float]] = []
    targets: list[Floats] = []
    for point, descriptor in zip(photo_points, photo_descriptors, strict=True):
        near = np.flatnonzero(np.linalg.norm(where - at(coarse, floats(point.pt)), axis=1) < NEAR)
        if len(near) == 0:
            continue
        distances = np.linalg.norm(scene_descriptors[near] - descriptor, axis=1)
        nearest = int(np.argmin(distances))
        if distances[nearest] > MOST_DESCRIPTOR_DISTANCE:
            continue
        sources.append(point.pt)
        targets.append(where[near[nearest]])
    if len(sources) < LEAST_POINTS:
        return f"only {len(sources)} matching points"
    source_array, target_array = floats(sources), floats(targets)
    matrix, inliers = cv2.estimateAffinePartial2D(
        source_array,
        target_array,
        method=cv2.RANSAC,
        ransacReprojThreshold=FIT_THRESHOLD,
        maxIters=20000,
        confidence=0.999,
    )
    if matrix is None or inliers is None or int(inliers.sum()) < LEAST_POINTS:
        return "the matching points fit no single shift and size"
    fitted = floats(matrix)
    # Over every match, not just the fit's own points, so a copy the model drew bent or
    # stretched shows as a large error.
    errors = np.linalg.norm(source_array @ fitted[:, :2].T + fitted[:, 2] - target_array, axis=1)
    return Fit(fitted, float(np.median(errors)), int(inliers.sum()))


def _coarse_place(photo: Pixels, mask: Pixels, scene: Pixels, start: Floats) -> Floats | None:
    """The best size and slide of the photo's product against the drawing, searched at a
    third of the size with the product's cut-out as the mask."""
    height, width = scene.shape[:2]
    small_scene = cv2.resize(
        cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY),
        None,
        fx=1 / COARSE,
        fy=1 / COARSE,
        interpolation=cv2.INTER_AREA,
    )
    middle = floats([photo.shape[1] / 2, photo.shape[0] / 2])
    centre = at(start, middle)
    reach = SLIDE // COARSE
    best_score, best = -1.0, None
    for size in SIZES:
        scale = float(start[0, 0]) * size
        trial = floats(
            [
                [scale, 0, centre[0] - scale * middle[0]],
                [0, scale, centre[1] - scale * middle[1]],
            ]
        )
        warped = cv2.warpAffine(photo, trial, (width, height), flags=cv2.INTER_AREA)
        warped_mask = cv2.warpAffine(mask, trial, (width, height), flags=cv2.INTER_AREA)
        ys, xs = np.nonzero(warped_mask > 127)
        if len(ys) < 50:
            continue
        top, bottom = max(SLIDE, int(ys.min())), min(height - SLIDE, int(ys.max()))
        left, right = max(SLIDE, int(xs.min())), min(width - SLIDE, int(xs.max()))
        if bottom - top < 20 or right - left < 20:
            continue
        template = cv2.resize(
            cv2.cvtColor(warped[top:bottom, left:right], cv2.COLOR_BGR2GRAY),
            None,
            fx=1 / COARSE,
            fy=1 / COARSE,
            interpolation=cv2.INTER_AREA,
        )
        template_mask = cv2.resize(
            warped_mask[top:bottom, left:right],
            (template.shape[1], template.shape[0]),
            interpolation=cv2.INTER_AREA,
        )
        y0, x0 = (top - SLIDE) // COARSE, (left - SLIDE) // COARSE
        area = small_scene[
            y0 : y0 + template.shape[0] + 2 * reach, x0 : x0 + template.shape[1] + 2 * reach
        ]
        if area.shape[0] < template.shape[0] or area.shape[1] < template.shape[1]:
            continue
        if template.std() < 1:
            continue
        scores = cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED, mask=template_mask)
        scores[~np.isfinite(scores)] = -1
        _, score, _, where = cv2.minMaxLoc(scores)
        if score > best_score:
            best_score = score
            best = trial.copy()
            best[0, 2] += (where[0] + x0) * COARSE - left
            best[1, 2] += (where[1] + y0) * COARSE - top
    return best
