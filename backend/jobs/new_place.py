"""New place: a plain shop photo's real product in a place and light the picture model draws.

The photo is laid in the tall frame on grey and the picture model draws a place and light
around the product while keeping it where it is. Code then finds the model's copy of the
product, cuts the real product out of the photo and pastes its own pixels over that copy,
shifted toward the copy's light so the room's warmth and soft shadows stay on it (#1506).
"""

import dataclasses
import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial

import cv2
import numpy as np
import numpy.typing as npt
import PIL.Image
from django.conf import settings

from chat.models import Message
from gateway.gateway import edit_picture
from jobs import body_measure
from jobs.models import Job

from . import notices, product_cut_out, relight, stand_in
from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .real_photo import PixelsNotPasted, opened_or_raise, save_picture

logger = logging.getLogger(__name__)

Pixels = npt.NDArray[np.uint8]
Floats = npt.NDArray[np.float32]

PURPOSE = "new_place_real_photo"
PROMPT = (
    "Image 1 is a tall frame with a real product photo placed in it, on grey. Keep the product "
    "exactly as it is: the same position, size and angle, every detail, every printed word and "
    "every colour. Replace the photo's plain background and all of the grey with the scene "
    "below, so the whole frame reads as one real photograph taken in that place and light. "
    "Nothing covers any part of the product. No people, no hands, no text and no second "
    "product.\nScene: "
)
# Prototype (real product in scene): the product is cut out of its photo by the cut-out model, so
# the photo's background can be any; people may be in the scene.
CUT_OUT_PROMPT = (
    "Image 1 is a tall frame with a real product cut out of its photo and placed on grey. Keep "
    "the product exactly as it is: do not move, turn, resize or redraw it; keep every detail, "
    "every printed word, every colour and every reflection. Replace all of the grey with the "
    "scene below, so the whole frame reads as one real photograph taken in that place and light, "
    "with the product resting or worn naturally in it and casting a soft shadow where it touches "
    "something. A chain, cord or strap joins the product exactly as the cut-out shows: continue "
    "it from its ends in the same thickness and look, the way the scene needs it (around a neck, "
    "over a surface), and add no ring, loop or connector the cut-out doesn't show. "
    "Nothing covers any part of the product. No text and no second product."
)
NO_PEOPLE = " No people and no hands."
# Prototype: with people in the scene, the product's real size, so they are drawn to scale.
REAL_SIZE = (
    " The product is about {mm:g} mm at its longest; draw any person, hand or face at the real "
    "size that goes with it."
)
GREY = (128, 128, 128)
# A photo pixel is product when its largest channel differs from the background colour by more.
BACKGROUND_DIFFERENCE = 28
# Neighbouring pixels this close (per channel) are one smooth stretch of background or shadow.
FLOOD_STEP = 3
# Pieces of the cut-out smaller than this share of its largest piece are specks.
SPECK_SHARE = 0.03
# Background-coloured spots inside the product smaller than this share of the photo are product.
SMALL_HOLE_SHARE = 0.002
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
MOST_ERROR = 3.0
# For a cut-out product the limit grows with its size in the frame: this share of its height.
ERROR_SHARE = 0.01
# The room's light is carried onto the pasted pixels over this share of the frame's width.
LIGHT_SPREAD = 0.04
LIGHT_STRENGTH = 0.85
# Where the lit pixels and the drawing differ by more than this (Lab units) on average over this
# many pixels, the drawing stays: that is the photo's leftover shadow, not product.
AGREE_SPREAD = 6.0
MOST_UNLIKE = 30.0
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
    widely from the photo (said in `note` when large)."""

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
    # Prototype (real product in scene): photo pixels to frame pixels where the real product was
    # pasted, the pasted body's cut-out (a file key), the photo that was pasted, the body's box in
    # the frame (left, top, right, bottom), and how its copy was found.
    matrix: tuple[tuple[float, ...], ...] | None = None
    body_mask: str = ""
    photo: str = ""
    body_box: tuple[int, int, int, int] | None = None
    found: str = ""
    # Prototype (true size): the pasted product's size against the laid size (`scale` is the
    # copy's), the warp that brought it there (centre x, centre y, scale, inner and outer
    # radius) and what code did about the copy's size, in plain words.
    pasted_scale: float = 1.0
    warp: tuple[float, ...] | None = None
    sized: str = ""
    # The photo-to-frame scale the product has at its true size (None when not known), so a
    # later picture made from this one is brought to the same size.
    true_scale: float | None = None
    # Prototype (true size by the body): the person measure, the true length it gave and the
    # resize asked (true over the copy); None when no person was measured.
    person: dict[str, object] | None = None
    # Prototype (relight): what the relight did to the pasted product, in plain words ("" when
    # it didn't run).
    relit: str = ""
    # Set when the copy didn't line up tightly and the real product was pasted at its best
    # same-shape fit anyway: what was off and what was covered, in plain words.
    loose: str = ""


def placement(size: tuple[int, int], share: float, centre_y: int) -> Placed:
    """A photo of `size` laid `share` of the frame's width wide, centred across, its middle at
    `centre_y` percent of the frame's height, kept inside the frame."""
    width = max(1, round(FRAME_WIDTH * share))
    height = max(1, round(size[1] * width / size[0]))
    if height > FRAME_HEIGHT:
        height = FRAME_HEIGHT
        width = max(1, round(size[0] * height / size[1]))
    left = (FRAME_WIDTH - width) // 2
    top = round(FRAME_HEIGHT * min(max(centre_y, 0), 100) / 100 - height / 2)
    return Placed(left, min(max(top, 0), FRAME_HEIGHT - height), width, height)


def _real_size(job: Job) -> str:
    mm = (job.product.product_look_parts or {}).get("longest_side_mm")
    if not isinstance(mm, int | float) or mm <= 0:
        return ""
    return REAL_SIZE.format(mm=round(float(mm), 1))


def make(
    job: Job,
    photo: str,
    place_and_light: str,
    share: float,
    centre_y: int,
    *,
    people: Sequence[tuple[str, str]] = (),
    no_people: bool = True,
    scale: str | None = None,
    true_size: bool = False,
    drawn_before: str | None = None,
    before_drawing: Callable[[str], None] | None = None,
    on_drawing: Callable[[], None] | None = None,
    checkpoint_key: str | None = None,
    locate: Locate | None = None,
    measure_person: MeasurePerson | None = None,
    mm: float | None = None,
) -> NewPlace:
    """The product of the photo at `photo`, cut out by the cut-out model, in a drawn
    `place_and_light`, laid as `placement` says. `people` are (picture key, line) of the cast
    the scene shows, sent after the frame; `no_people` asks for none, else `scale` (the
    frame's real scale in body terms) or the product's real size is told. `true_size`: the
    photo was laid at the product's true size, so a copy drawn bigger or smaller is warped to
    that size (`to_true_size`). `drawn_before` reuses a
    picture the model drew for this call before. `before_drawing` is given the request just
    before the paid call and `on_drawing` called as it starts; the result is saved once under
    `checkpoint_key` when one is given. `locate` boxes the model's copy in the drawing when
    nothing else finds it (by default the vision finder, for a job). `measure_person` (with
    the product's longest side `mm`) measures the person in the pasted picture: when it
    gives a scale, the true size is set by that person as drawn, not by the frame; when the
    picture has a person it can't measure, the size is left as drawn and nothing is said."""
    if locate is None and job is not None:
        from agents.scene_agent import zoomed_guide

        locate = partial(zoomed_guide.find_copy_box, job, photo)
    picture = opened_or_raise(photo, PixelsNotPasted, "the photo file")
    placed = placement(picture.size, share, centre_y)
    soft, body = product_cut_out.body_of(photo)
    lines = "".join(f" Image {number}: {line}" for number, (_, line) in enumerate(people, start=2))
    prompt = (
        CUT_OUT_PROMPT
        + (NO_PEOPLE if no_people else scale or _real_size(job))
        + lines
        + "\nScene: "
        + " ".join(place_and_light.split())
    )
    key = drawn_before
    if key is None:
        canvas = PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), GREY)
        # Laid with its strand ends and without the photo's background blended into thin
        # parts; the paste below still uses the photo and body as they are.
        lay = product_cut_out.laying_mask(photo, soft, body)
        clean = PIL.Image.fromarray(
            product_cut_out.without_fringe(np.asarray(picture.convert("RGB")), lay, body)
        )
        laid = clean.resize((placed.width, placed.height), PIL.Image.Resampling.LANCZOS)
        alpha = PIL.Image.fromarray(lay, mode="L").resize(
            (placed.width, placed.height), PIL.Image.Resampling.LANCZOS
        )
        canvas.paste(laid, (placed.left, placed.top), alpha)
        canvas_file = save_picture(canvas, "new-place-canvas.png")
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

    def as_drawn(note: str, error: float | None = None, points: int = 0) -> NewPlace:
        file = save_picture(drawn, "new-place-drawn.png", checkpoint_key=checkpoint_key)
        return NewPlace(file, prompt, placed, False, error=error, points=points, note=note)

    own = _bgr(picture)
    scene = _bgr(drawn)

    def over_stand_in(why: str) -> NewPlace:
        """Prototype (stand-in): the copy didn't line up, so it is covered and the real product
        pasted over it (`stand_in.paste_over`); the drawing as it is when that can't be done."""
        made = stand_in_or_why(why)
        return as_drawn(made) if isinstance(made, str) else made

    def stand_in_or_why(
        why: str,
        at: Floats | None = None,
        true_scale: float | None = None,
        by_person: bool = False,
    ) -> NewPlace | str:
        """The real product pasted over the model's copy (found by the finder, or known to lie
        at `at`), at `true_scale` when given (set by the person when `by_person`); or why not."""
        made = _stand_in_paste(
            photo,
            own,
            soft,
            body,
            scene,
            key,
            locate if at is None else known_box(body, at),
            measure_person if true_scale is None else None,
            mm,
            true_scale if true_scale is not None else float(start[0, 0]) if true_size else None,
            by_person=by_person,
        )
        if isinstance(made, str):
            return f"{why}; {made}"
        pasted_in, done, said = made
        pasted_in, relit = relit_or_plain(
            job, pasted_in, done.solid, done.matrix, "starting picture"
        )
        file = save_picture(
            PIL.Image.fromarray(np.ascontiguousarray(pasted_in[:, :, ::-1])),
            "new-place.png",
            checkpoint_key=checkpoint_key,
        )
        scale_done = float(np.hypot(done.matrix[0, 0], done.matrix[1, 0]))
        return NewPlace(
            file,
            prompt,
            placed,
            True,
            scale=scale_done / float(start[0, 0]),
            matrix=_rows(done.matrix),
            body_mask=product_cut_out.save_mask(done.solid, "new-place-body.png"),
            photo=photo,
            body_box=box_in_frame(done.solid, done.matrix),
            found=f"{STAND_IN}, after: {why}",
            loose=said,
            pasted_scale=scale_done / float(start[0, 0]),
            true_scale=scale_done if done.how.startswith("true size") else None,
            relit=relit,
        )

    if not body.any():
        return as_drawn("no product found in the photo")
    start = _floats(
        [
            [placed.width / own.shape[1], 0, placed.left],
            [0, placed.height / own.shape[0], placed.top],
        ]
    )
    found, how = find_copy(own, body, scene, start)
    if not isinstance(found, str):
        found = _not_collapsed(found, start)
    loose = ""
    if isinstance(found, str) or found.error > most_error(body, found.matrix):
        why = found if isinstance(found, str) else f"line-up error {found.error:.1f} px"
        fit = loose_fit(own, body, scene, start, None if isinstance(found, str) else found.matrix)
        if fit is not None:
            insane = loose_insane(own, body, scene, start, fit)
            if insane:
                why = f"{why}; the best same-shape fit {insane}"
                fit = None
        by_shape = ""
        anyway, leftover = (
            (None, 1.0) if fit is None else paste_anyway(own, body, scene, fit.matrix)
        )
        if anyway is None:
            # No loose fit, or one that doesn't sit on the copy (a few chance matches over the
            # whole frame): lined up by its outline instead.
            shaped = shape_or_boxed_fit(own, body, scene, start, locate, key)
            if isinstance(shaped, str):
                return over_stand_in(f"{why}; {shaped}")
            fit, shaped_how = shaped
            where = (
                ""
                if shaped_how == "by its outline"
                else " inside the box where a vision check saw the model's copy"
            )
            by_shape = (
                f"too few matching points, so it was lined up by its outline{where} "
                f"({fit.error:.1f} px off the drawing's edges); "
            )
            anyway, leftover = paste_anyway(own, body, scene, fit.matrix)
        if anyway is None:
            return over_stand_in(
                f"{why}; the copy's leftover beside the real product would be "
                f"{leftover:.0%} of its area and thicker than a thin rim, too much to cover"
            )
        pasted = anyway
        assert fit is not None, "a paste was made, so a fit was found"
        off = "" if isinstance(found, str) else f" (off by {found.error:.1f} px at one fit)"
        if by_shape:
            loose = (
                f"{by_shape}the real product was pasted there and the copy's leftover beside "
                f"it was covered ({leftover:.0%} of the product's area)"
            )
            how = f"{shaped_how}, after: {why}"
        else:
            loose = (
                f"the model's copy didn't line up at one same-shape fit{off}, so the real "
                f"product was pasted at its best fit ({fit.points} matching points) and the "
                f"copy's leftover beside it was covered ({leftover:.0%} of the product's area)"
            )
            how = f"best same-shape fit, after: {why}"
        found, drawn_share = fit, 0.0
    else:
        pasted, drawn_share = _pasted(own, body, scene, found.matrix, whole=True)
    matrix, warp, sized = found.matrix, None, ""
    true_at = float(start[0, 0]) if true_size else None
    person: dict[str, object] | None = None
    by_person = False
    rough = False
    grow_back = False
    about_right = False
    if measure_person is not None and mm:
        measured_key = save_picture(
            PIL.Image.fromarray(np.ascontiguousarray(pasted[:, :, ::-1])), "new-place-measured.png"
        )
        scale_by = measure_person(measured_key)
        if scale_by is not None:
            # Prototype (X): with a person in the picture, a product drawn too big next to
            # them is shrunk toward its true size by the body. When the body was measured, a
            # product drawn smaller than laid grows back to the laid size (as before the body
            # measure), never past its true size by the body; never a frame-based shrink.
            found_scale = float(np.hypot(found.matrix[0, 0], found.matrix[1, 0]))
            person = {"measure": scale_by if isinstance(scale_by, str) else scale_by.form()}
            body_at = None
            if not isinstance(scale_by, str):
                ys, xs = np.nonzero(body > 127)
                longest = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
                body_at = mm / 10 * scale_by.per_cm / longest
                person["true_px"] = round(mm / 10 * scale_by.per_cm, 1)
                person["s_asked"] = round(body_at / found_scale, 3)
            rough = isinstance(scale_by, body_measure.BodyScale) and scale_by.rough
            if (
                body_at is not None
                and body_at < found_scale
                and not near_enough(body_at / found_scale, by_person=True, rough=rough)
            ):
                true_at, by_person = body_at, True
            else:
                about_right = body_at is not None and near_enough(
                    body_at / found_scale, by_person=True, rough=rough
                )
                # A person who can't be measured: left as drawn, nothing said. A measured
                # person sets the size; the frame only when nothing in the picture gives scale.
                grow_to = body_at if body_at is not None else None
                true_at = grow_to if grow_to is not None and grow_to > found_scale else None
                grow_back = true_at is not None
    if true_at is not None:
        sizing = to_true_size(
            own,
            soft,
            body,
            scene,
            pasted,
            found.matrix,
            true_at,
            loose=bool(loose),
            by_person=by_person,
            grow_back=grow_back,
            rough=rough,
        )
        if isinstance(sizing, str):
            # Prototype (stand-in): the copy can't be brought to the product's true size where
            # it is drawn, so it is covered and the real product pasted over it at that size.
            instead = stand_in_or_why(
                sizing, at=found.matrix, true_scale=true_at, by_person=by_person or grow_back
            )
            if not isinstance(instead, str):
                return dataclasses.replace(instead, person=person)
            sized = sizing
        elif sizing is not None:
            pasted, matrix, warp, sized = sizing
        elif about_right:
            sized = ABOUT_RIGHT
    elif about_right:
        sized = ABOUT_RIGHT
    if person is not None:
        person["s_done"] = warp[2] if warp else 1.0
    pasted, relit = relit_or_plain(job, pasted, body, matrix, "starting picture")
    file = save_picture(
        PIL.Image.fromarray(np.ascontiguousarray(pasted[:, :, ::-1])),
        "new-place.png",
        checkpoint_key=checkpoint_key,
    )
    middle = _floats([own.shape[1] / 2, own.shape[0] / 2])
    shift = _at(found.matrix, middle) - _at(start, middle)
    note = ""
    if drawn_share > NOTED_DRAWN_SHARE:
        note = f"{drawn_share:.0%} of the product kept the picture model's copy"
    return NewPlace(
        file,
        prompt,
        placed,
        True,
        shift_x=float(shift[0]),
        shift_y=float(shift[1]),
        scale=float(np.hypot(found.matrix[0, 0], found.matrix[1, 0]) / start[0, 0]),
        error=found.error,
        points=found.points,
        drawn_share=drawn_share,
        note=note,
        matrix=_rows(matrix),
        body_mask=product_cut_out.save_mask(body, "new-place-body.png"),
        photo=photo,
        body_box=box_in_frame(body, matrix),
        found=how,
        loose=loose,
        pasted_scale=float(np.hypot(matrix[0, 0], matrix[1, 0]) / start[0, 0]),
        warp=warp,
        sized=sized,
        true_scale=true_at,
        person=person,
        relit=relit,
    )


# Prototype (true size): the picture model draws its copy of a product laid at its true size
# bigger or smaller than laid (a 9 mm cross 1.2-1.7x, a 64 mm pendant 0.67-0.82x; 15 tries).
# Cutting the copy down and covering the rest left a pasted sticker, so instead the picture is
# warped smoothly around the copy until it is the true size: the chain, bail, shadow and light
# drawn with it shrink or grow along, and the warp eases back to no change further out.
WARP_TOLERANCE = 0.10
# The warp corrects the size at most this far (true size / copy size); past it the shading of
# skin streaks toward the product (0.45 did, 0.62-0.71 stayed clean), so the rest is told.
WARP_LEAST = 0.6
WARP_MOST = 1.6
# A product is never shrunk below this length (frame pixels): smaller, it is a dot. A product
# whose true size is smaller is shrunk toward it only this far.
TRUE_SIZE_LEAST_PX = 14
# Prototype (true size by the body): measured against the person as drawn, the measure itself
# varies up to about 13% between runs, so a copy within this of its true size is left alone.
BODY_TOLERANCE = 0.15
# The scaled disc reaches this many times the copy's farthest point from the warp's centre:
# more round the chain point (the product hangs off to one side), less round its own centre.
WARP_INNER = 1.3
WARP_INNER_OWN_CENTRE = 1.15
# The ring between the scaled disc and the untouched picture may stretch a small square in one
# direction by at most this much (1.6 showed nothing on necks and a box; the edge stop keeps
# straight lines out of the ring).
WARP_MOST_STRETCH = 1.6
# A ring ends near the first strong edge across it that does not run toward the centre (a box
# wall, a neckline, a table edge): an edge inside the ring would bend.
WARP_EDGE_STRENGTH = 8.0
WARP_EDGE_MARGIN = 1.1
WARP_EDGE_ARC = 20
WARP_EDGE_BLUR = 2.0
WARP_SUPERSAMPLE = 2
# A copy drawn bigger is pasted over first and then shrunk with the picture (crisper); a copy
# drawn smaller is grown with the picture first and pasted over after.
PASTE_THEN_SHRINK = True


def strand_anchor(soft: Pixels, body: Pixels) -> Floats:
    """The photo point (x, y) where the strand the cut-out took off the body (a chain, cord or
    strap) meets it, so a hanging product keeps its place on the drawn chain when its size
    changes; the body's centre when it has no strand."""
    real = (body > 127).astype(np.uint8)
    ys, xs = np.nonzero(real)
    centre = _floats([(xs.min() + xs.max() + 1) / 2, (ys.min() + ys.max() + 1) / 2])
    strand = ((soft > product_cut_out.SOLID) & (real == 0)).astype(np.uint8)
    count, labels = cv2.connectedComponents(strand)
    longest = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
    ring = (cv2.dilate(real, np.ones((5, 5), np.uint8)) > 0) & (real == 0)
    touching = np.zeros(real.shape, bool)
    for label in range(1, count):
        piece = labels == label
        py, px = np.nonzero(piece)
        # A strand runs on away from the body; edge fuzz around the body does not.
        if max(int(py.max() - py.min()), int(px.max() - px.min())) + 1 < 0.2 * longest:
            continue
        touching |= piece & ring
    if not touching.any():
        return centre
    ty, tx = np.nonzero(touching)
    return _floats([tx.mean(), ty.mean()])


def _smooth(t: Floats) -> Floats:
    t = np.clip(t, 0.0, 1.0)
    return np.asarray(t * t * t * (t * (6 * t - 15) + 10), np.float32)


def _source_radius(rho: Floats, scale: float, inner: float, outer: float) -> Floats:
    """For a radius `rho` in the warped picture, the radius in the picture it is taken from."""
    shrunk = scale * inner
    ease = _smooth((rho - shrunk) / (outer - shrunk))
    ring = inner + (rho - shrunk) * (outer - inner) / (outer - shrunk)
    source = np.where(rho <= shrunk, rho / scale, (1 - ease) * ring + ease * rho)
    return np.asarray(np.where(rho >= outer, rho, source), np.float32)


def ring_stretch(scale: float, inner: float, outer: float) -> float:
    """How much the ring stretches or squeezes the picture along the radius, at worst
    (1 = no change). Across the radius it changes from the disc's scale to none, as it must."""
    rho = np.linspace(scale * inner, outer, 400, dtype=np.float32)
    along = np.maximum(np.gradient(_source_radius(rho, scale, inner, outer), rho), 1e-6)
    return float(np.maximum(along, 1 / along).max())


def edge_free_radius(picture: Pixels, centre: tuple[float, float], start: float) -> float:
    """The radius from `centre`, past `start`, where the first strong edge that does not run
    toward the centre lies (infinity when none in the picture)."""
    gray = cv2.GaussianBlur(
        cv2.cvtColor(picture, cv2.COLOR_RGB2GRAY).astype(np.float32), (0, 0), WARP_EDGE_BLUR
    )
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3) / 8
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3) / 8
    height, width = gray.shape
    cx, cy = centre
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    dx, dy = xs - cx, ys - cy
    rho = np.sqrt(dx * dx + dy * dy) + 1e-6
    across = np.abs(gx * dx + gy * dy) / rho
    reach = int(min(np.hypot(max(cx, width - cx), max(cy, height - cy)), 4 * start + 400))
    polar = cv2.warpPolar(
        across, (reach, 360), (cx, cy), reach, cv2.WARP_POLAR_LINEAR | cv2.INTER_LINEAR
    )
    # An edge counts when it holds over WARP_EDGE_ARC degrees of the ring: a wall or neckline
    # across the ring does, a thin chain or a speck crossing it does not.
    polar = cv2.blur(polar, (1, 5), borderType=cv2.BORDER_WRAP)
    arc = (polar > WARP_EDGE_STRENGTH).sum(axis=0)
    radii = np.arange(reach, dtype=np.float32) * 1.0
    strong = np.nonzero((radii > start) & (arc >= WARP_EDGE_ARC))[0]
    return float(radii[strong[0]]) if len(strong) else float("inf")


def _ring_for(
    picture: Pixels, centre: tuple[float, float], scale: float, inner: float
) -> tuple[float | None, str]:
    """The smallest outer radius whose ring keeps within WARP_MOST_STRETCH and ends before the
    first strong edge across it; None and why when there is none."""
    limit = WARP_EDGE_MARGIN * edge_free_radius(picture, centre, inner)
    # Prototype: the whole warp zone stays inside the picture, so no sample comes from outside
    # the frame and its borders don't move.
    height, width = picture.shape[:2]
    border = min(centre[0], centre[1], width - 1 - centre[0], height - 1 - centre[1])
    outer = inner * max(1.2, scale + 0.2)
    while outer <= limit and outer <= inner * 12:
        if ring_stretch(scale, inner, outer) <= WARP_MOST_STRETCH:
            if outer > border:
                return None, f"the picture's border {max(border, 0):.0f} px away would bend"
            return outer, ""
        outer *= 1.05
    if outer > limit:
        return None, f"an edge {limit / WARP_EDGE_MARGIN:.0f} px away would bend"
    return None, "the ring would stretch too much"


def warp_about(
    picture: Pixels, centre: tuple[float, float], scale: float, inner: float, outer: float
) -> Pixels:
    """`picture` scaled by `scale` about `centre` inside the disc of source radius `inner`,
    easing back to no change at radius `outer`; untouched beyond it. Drawn at WARP_SUPERSAMPLE
    times the size and shrunk back, so fine lines stay clean."""
    height, width = picture.shape[:2]
    cx, cy = centre
    x0, x1 = max(0, int(cx - outer - 3)), min(width, int(np.ceil(cx + outer + 3)))
    y0, y1 = max(0, int(cy - outer - 3)), min(height, int(np.ceil(cy + outer + 3)))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return picture
    times = WARP_SUPERSAMPLE
    big = cv2.resize(picture, (width * times, height * times), interpolation=cv2.INTER_CUBIC)
    ys, xs = np.mgrid[y0 * times : y1 * times, x0 * times : x1 * times].astype(np.float32)
    dx, dy = xs - cx * times, ys - cy * times
    rho = np.sqrt(dx * dx + dy * dy) + 1e-6
    source = _source_radius(rho, scale, inner * times, outer * times)
    map_x = np.asarray(cx * times + dx / rho * source, np.float32)
    map_y = np.asarray(cy * times + dy / rho * source, np.float32)
    warped = big.copy()
    warped[y0 * times : y1 * times, x0 * times : x1 * times] = cv2.remap(
        big, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )
    out = cv2.resize(warped, (width, height), interpolation=cv2.INTER_AREA)
    result = picture.copy()
    result[y0:y1, x0:x1] = out[y0:y1, x0:x1]
    return np.asarray(result, np.uint8)


def to_true_size(
    photo: Pixels,
    soft: Pixels,
    body: Pixels,
    scene: Pixels,
    pasted: Pixels,
    matrix: Floats,
    laid: float,
    *,
    loose: bool,
    by_person: bool = False,
    grow_back: bool = False,
    rough: bool = False,
) -> tuple[Pixels, Floats, tuple[float, ...], str] | str | None:
    """The picture warped around the copy found at `matrix` (the real product pasted over it
    in `pasted`) until the product is its true size (photo-to-frame `laid`), or as near as
    WARP_LEAST-WARP_MOST allows: the picture, the real product's matrix in it, the warp
    (centre x, centre y, scale, inner, outer) and what code did. None when the copy is near
    the true size or the true size is too small to show; what was left and why as a fact when
    no warp fits."""
    found = float(np.hypot(matrix[0, 0], matrix[1, 0]))
    wanted = laid / found
    ys, xs = np.nonzero(body > 127)
    longest = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
    goal = floored(longest * found, longest * laid) / (longest * found)
    if near_enough(goal, by_person=by_person, rough=rough):
        return None
    beside = beside_person(rough=rough) if by_person else ""
    scale = float(np.clip(goal, WARP_LEAST, WARP_MOST))
    shrink_first = scale < 1 and PASTE_THEN_SHRINK
    picture = pasted if shrink_first else scene
    points = _floats(np.column_stack([xs, ys])) @ matrix[:, :2].T + matrix[:, 2]
    middle = _floats([(xs.min() + xs.max() + 1) / 2, (ys.min() + ys.max() + 1) / 2])
    anchor = strand_anchor(soft, body)
    centres = [(anchor, WARP_INNER)]
    if float(np.hypot(*(anchor - middle))) > 1:
        centres.append((middle, WARP_INNER_OWN_CENTRE))
    ring = _warp_ring(
        picture, [(_at(matrix, point), share) for point, share in centres], points, scale
    )
    if isinstance(ring, str):
        if grow_back:
            # Prototype (X): the grow back to the laid size keeps the words it had before the
            # body measure; "a redraw comes out about the same size" lets the agent move on.
            return (
                f"the product is drawn at about {1 / wanted:.2f} of its real size against the "
                "people and things around it; code can't correct that here without bending "
                f"what is drawn close to it ({ring}), and a redraw comes out about the same "
                "size, so it stays as drawn"
            )
        return cannot_line(1 / wanted, ring, beside)
    cx, cy, inner, outer = ring
    sized = _floats(
        np.hstack([matrix[:, :2] * scale, (scale * (matrix[:, 2] - [cx, cy]) + [cx, cy])[:, None]])
    )
    if shrink_first:
        out = warp_about(pasted, (cx, cy), scale, inner, outer)
    else:
        grown = warp_about(scene, (cx, cy), scale, inner, outer)
        if loose:
            again, _ = paste_anyway(photo, body, grown, sized)
            if again is None:
                return (
                    f"the model drew the product {1 / wanted:.2f} times its true size{beside}; "
                    "once resized its copy's leftover was too much to cover, so it is at the "
                    "model's size"
                )
            out = again
        else:
            out, _ = _pasted(photo, body, grown, sized, whole=True)
    return (
        out,
        sized,
        (round(cx, 1), round(cy, 1), round(scale, 3), round(inner, 1), round(outer, 1)),
        resized_line(1 / wanted, wanted / scale, beside),
    )


def near_enough(goal: float, *, by_person: bool, rough: bool = False) -> bool:
    """Whether a product `goal` (true over now) from its true size is left as it is: within
    the tolerance of how it was measured (by the thumbnail alone: within
    THUMBNAIL_LEAST_OFF times either way)."""
    if rough:
        return max(goal, 1 / goal) <= body_measure.THUMBNAIL_LEAST_OFF
    return abs(goal - 1) <= (BODY_TOLERANCE if by_person else WARP_TOLERANCE)


def beside_person(*, rough: bool) -> str:
    """How a size next to the person is said."""
    return " next to the person as drawn" + (", measured by their thumbnail" if rough else "")


def floored(now: float, true: float) -> float:
    """The length (frame pixels) a product `now` long is brought to when `true` long is its
    true size: the true size, but never shrunk below TRUE_SIZE_LEAST_PX."""
    if true >= TRUE_SIZE_LEAST_PX or true >= now:
        return true
    return min(now, float(TRUE_SIZE_LEAST_PX))


def resized_line(drawn: float, left: float, beside: str) -> str:
    """What code did, in plain words: the product drawn `drawn` times its true size, `left`
    (true over now) still to go after the resize."""
    still = (
        f"; it is still {1 / left:.2f} times its true size, as far as a resize goes cleanly"
        if abs(left - 1) > 0.02
        else ""
    )
    return (
        f"the model drew the product {drawn:.2f} times its true size{beside}, so code resized "
        f"the picture around it smoothly, with its chain, shadow and light{still}"
    )


def cannot_line(drawn: float, why: str, beside: str) -> str:
    """No warp fits: the product's size as drawn, as a fact."""
    return (
        f"the product is drawn about {drawn:.2f} times its real size{beside}; code can't "
        f"resize it here without bending what is drawn close to it ({why}), so it stays as drawn"
    )


def _warp_ring(
    picture: Pixels,
    centres: Sequence[tuple[Floats, float]],
    points: Floats,
    scale: float,
) -> tuple[float, float, float, float] | str:
    """The first centre (frame point, share) whose disc around the product `points` gets a
    clean ring: centre x, centre y, inner and outer radius; else why none did."""
    why = []
    for point, share in centres:
        cx, cy = (float(v) for v in point)
        inner = share * float(np.hypot(points[:, 0] - cx, points[:, 1] - cy).max())
        outer, reason = _ring_for(picture, (cx, cy), scale, inner)
        if outer is not None:
            return cx, cy, inner, outer
        why.append(reason)
    return "; ".join(why)


def warp_box(
    picture: Pixels, box: tuple[float, float, float, float], goal: float
) -> tuple[Pixels, tuple[float, ...]] | str:
    """Prototype (true size by the body): a drawn picture (no pasted product) warped by `goal`
    (clamped to WARP_LEAST-WARP_MOST) around the product in `box` (left, top, right, bottom in
    frame pixels): first about the box's top middle, where a hanging product meets its chain,
    then about its centre. The picture and the warp; or why no warp fits."""
    left, top, right, bottom = box
    scale = float(np.clip(goal, WARP_LEAST, WARP_MOST))
    corners = _floats([[left, top], [right, top], [left, bottom], [right, bottom]])
    middle = _floats([(left + right) / 2, (top + bottom) / 2])
    hang = _floats([(left + right) / 2, top])
    ring = _warp_ring(
        picture, [(hang, WARP_INNER), (middle, WARP_INNER_OWN_CENTRE)], corners, scale
    )
    if isinstance(ring, str):
        return ring
    cx, cy, inner, outer = ring
    out = warp_about(picture, (cx, cy), scale, inner, outer)
    return out, (round(cx, 1), round(cy, 1), round(scale, 3), round(inner, 1), round(outer, 1))


def most_error(body: Pixels, matrix: Floats) -> float:
    """The largest line-up error a paste of the cut-out `body` at `matrix` may have: MOST_ERROR,
    or ERROR_SHARE of the body's height in the frame when that is more."""
    _, top, _, bottom = box_in_frame(body, matrix)
    return max(MOST_ERROR, ERROR_SHARE * (bottom - top))


def _rows(matrix: Floats) -> tuple[tuple[float, ...], ...]:
    return tuple(tuple(float(v) for v in row) for row in matrix)


def box_in_frame(body: Pixels, matrix: Floats) -> tuple[int, int, int, int]:
    """The product body's box (left, top, right, bottom) in the frame at `matrix`."""
    ys, xs = np.nonzero(body)
    corners = _floats(
        [
            [xs.min(), ys.min()],
            [xs.max() + 1, ys.min()],
            [xs.min(), ys.max() + 1],
            [xs.max() + 1, ys.max() + 1],
        ]
    )
    placed = corners @ matrix[:, :2].T + matrix[:, 2]
    left, top = placed.min(axis=0)
    right, bottom = placed.max(axis=0)
    return round(float(left)), round(float(top)), round(float(right)), round(float(bottom))


# A product drawn smaller than this share of its photo's size is lined up on an enlarged cut of
# the drawing around it, so the matching finds enough points on it.
SMALL_SCALE = 0.5
MOST_ENLARGE = 4.0


def _closer_line_up(photo: Pixels, body: Pixels, scene: Pixels, start: Floats) -> _Fit | str:
    """`_line_up`; for a product drawn small, again on an enlarged cut of the drawing around
    where `start` lays it, the fit brought back to frame pixels."""
    found = _line_up(photo, body, scene, start)
    scale = float(np.hypot(start[0, 0], start[1, 0]))
    if not isinstance(found, str) or scale >= SMALL_SCALE:
        return found
    ys, xs = np.nonzero(body)
    corners = _floats([[xs.min(), ys.min()], [xs.max() + 1, ys.max() + 1]])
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
    to_cut = _floats([[times, 0, -times * x0], [0, times, -times * y0]])
    near = _floats(to_cut[:, :2] @ start[:, :2])
    start_cut = np.hstack([near, (to_cut[:, :2] @ start[:, 2] + to_cut[:, 2])[:, None]])
    closer = _line_up(photo, body, np.ascontiguousarray(cut), _floats(start_cut))
    if isinstance(closer, str):
        return f"{found}; enlarged: {closer}"
    back = _floats(
        np.hstack([closer.matrix[:, :2] / times, (closer.matrix[:, 2] / times + [x0, y0])[:, None]])
    )
    return _Fit(back, closer.error / times, closer.points)


# Matching points anywhere in the frame: a match counts when its best scene point is clearly
# closer than the second best (Lowe's ratio), and the fit allows this many pixels off.
RATIO = 0.8
ANYWHERE_THRESHOLD = 10.0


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
    sources = _floats([photo_points[m.queryIdx].pt for m in good])
    targets = _floats([scene_points[m.trainIdx].pt for m in good])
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
    return _floats(matrix)


# The whole-frame search tries the product at these sizes of where it was laid.
ANYWHERE_SIZES = np.arange(0.6, 1.5, 0.02)


# A line-up that lays the product under this share of the laid size has collapsed (few
# matches close together): it is no line-up.
LEAST_FIT_SHARE = 0.25


def _not_collapsed(found: _Fit, start: Floats) -> _Fit | str:
    """`found`, or why it is no line-up: one that shrinks the product to (nearly) a point
    passes the error limit with every point mapped together, and can't be pasted."""
    share = float(np.hypot(found.matrix[0, 0], found.matrix[1, 0])) / float(
        np.hypot(start[0, 0], start[1, 0])
    )
    if share < LEAST_FIT_SHARE:
        return f"the line-up shrank the product to {share:.2f} of the laid size"
    return found


def find_copy(photo: Pixels, body: Pixels, scene: Pixels, start: Floats) -> tuple[_Fit | str, str]:
    """Where the drawing's copy of the product body lies: lined up near where it was laid
    first; if that fails, matched by points over the whole frame, then searched over it at many
    sizes, each lined up again from there. Also says how it was found."""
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
        _, score, _, at = cv2.minMaxLoc(scores)
        if score > best_score:
            best_score = score
            best = _floats([[scale, 0, at[0] - scale * x0], [0, scale, at[1] - scale * y0]])
    if best is None:
        return first, "not found"
    again = _closer_line_up(photo, body, scene, best)
    if isinstance(again, str):
        return f"{first}; over the whole frame: {again}", "not found"
    return again, f"over the whole frame (score {best_score:.3f}), after: {first}"


def paste_again(
    photo_key: str, body_key: str, scene_key: str, matrix: Floats, *, name: str
) -> tuple[str, float] | None:
    """The photo's product body pasted over the picture at `scene_key` where `matrix` lays it
    (a closer cut of a pasted picture): the new picture's key and the share of the product where
    the picture was kept. None when a file can't be opened."""
    try:
        own = _bgr(opened_or_raise(photo_key, PixelsNotPasted, "the photo file"))
        scene = _bgr(opened_or_raise(scene_key, PixelsNotPasted, "the picture"))
        body = product_cut_out.open_mask(body_key)
    except PixelsNotPasted, OSError:
        return None
    pasted, share = _pasted(own, body, scene, matrix, whole=True)
    return save_picture(PIL.Image.fromarray(np.ascontiguousarray(pasted[:, :, ::-1])), name), share


def _longest(body: Pixels) -> int:
    """The longest side of the product body's box, in its photo's pixels."""
    ys, xs = np.nonzero(body > 127)
    return max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1


def known_box(body: Pixels, matrix: Floats) -> Locate:
    """A finder that answers where the body lies at `matrix`, as shares of the frame."""
    left, top, right, bottom = box_in_frame(body, matrix)
    box = (left / FRAME_WIDTH, top / FRAME_HEIGHT, right / FRAME_WIDTH, bottom / FRAME_HEIGHT)
    return lambda _key: box


def _end_over_stand_in(
    photo_key: str,
    own: Pixels,
    body: Pixels,
    scene: Pixels,
    scene_key: str,
    locate: Locate | None,
    true_scale: float | None,
    name: str,
    why: str,
    job: Job | None = None,
    *,
    by_person: bool = False,
) -> tuple[str, Floats, str, Sizing] | str:
    """Prototype (stand-in) for a picture made from a pasted one: the copy covered and the
    real product pasted over it, at `true_scale` when known (set by the person in this
    picture when `by_person`); or why not."""
    soft, _ = product_cut_out.body_of(photo_key)
    made = _stand_in_paste(
        photo_key,
        own,
        soft,
        body,
        scene,
        scene_key,
        locate,
        None,
        None,
        true_scale,
        by_person=by_person,
    )
    if isinstance(made, str):
        return f"{why}; {made}"
    pasted, done, said = made
    if not by_person:
        # The size came from the picture this one was made from, however that was set.
        said = said.replace(
            "true size by the frame", "the true size of the picture it was made from"
        )
    pasted, relit = relit_or_plain(job, pasted, done.solid, done.matrix, name)
    picture = PIL.Image.fromarray(np.ascontiguousarray(pasted[:, :, ::-1]))
    return (
        save_picture(picture, name),
        done.matrix,
        f"{STAND_IN}, after: {why}",
        Sizing(said=said, relit=relit),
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
) -> tuple[str, Floats, str, Sizing] | str:
    """In a picture the model made from a pasted one (an edit or an end picture), find its copy
    of the product body near `near` (else over the whole frame) and paste the real pixels over
    it: the new key, the matrix, how it was found and what code did about its size; or why
    not. With `true_scale` (the product's photo-to-frame scale at its true size) the picture
    is brought to that size the same way as the picture it was made from. `measure_person`
    (with the product's longest side `mm`) measures the person in this picture: when it
    gives a scale, that sets the true size instead (the camera may have moved)."""
    try:
        own = _bgr(opened_or_raise(photo_key, PixelsNotPasted, "the photo file"))
        drawn = opened_or_raise(scene_key, PixelsNotPasted, "the picture")
        body = product_cut_out.open_mask(body_key)
    except PixelsNotPasted, OSError:
        return "a file could not be opened"
    by_person = False
    if measure_person is not None and mm:
        scale_by = measure_person(scene_key)
        if isinstance(scale_by, body_measure.BodyScale):
            true_scale, by_person = mm / 10 * scale_by.per_cm / _longest(body), True
    scene = _bgr(drawn.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS))
    found, how = find_copy(own, body, scene, near)
    if not isinstance(found, str):
        # A line-up that shrinks the product to a point is no line-up (as for a fresh paste).
        found = _not_collapsed(found, near)
    if isinstance(found, str) or found.error > most_error(body, found.matrix):
        # Not lined up tightly: the same path as a fresh paste. The best same-shape fit (when
        # sane), else the outline; the copy's leftover covered either way.
        why = found if isinstance(found, str) else f"line-up error {found.error:.1f} px"
        loose = loose_fit(own, body, scene, near, None if isinstance(found, str) else found.matrix)
        if loose is not None and (insane := loose_insane(own, body, scene, near, loose)):
            why, loose = f"{why}; the best same-shape fit {insane}", None
        anyway = None if loose is None else paste_anyway(own, body, scene, loose.matrix)[0]
        if loose is not None and anyway is not None:
            fit, fitted_how = loose, "best same-shape fit"
        else:
            shaped = shape_or_boxed_fit(own, body, scene, near, locate, scene_key)
            if isinstance(shaped, str):
                return _end_over_stand_in(
                    photo_key,
                    own,
                    body,
                    scene,
                    scene_key,
                    locate,
                    true_scale,
                    name,
                    f"{why}; {shaped}",
                    job,
                    by_person=by_person,
                )
            fit, fitted_how = shaped
            anyway, leftover = paste_anyway(own, body, scene, fit.matrix)
            if anyway is None:
                return _end_over_stand_in(
                    photo_key,
                    own,
                    body,
                    scene,
                    scene_key,
                    locate,
                    true_scale,
                    name,
                    f"{why}; the copy's leftover would be {leftover:.0%} of the product's area",
                    job,
                    by_person=by_person,
                )
        out, matrix, sizing = _resized(
            photo_key,
            own,
            body,
            scene,
            anyway,
            fit.matrix,
            true_scale,
            loose=True,
            by_person=by_person,
        )
        if sizing.said and sizing.warp is None and true_scale is not None:
            # Prototype (stand-in): no warp brings it to its true size, so the copy is covered
            # and the real product pasted over it at that size.
            instead = _end_over_stand_in(
                photo_key,
                own,
                body,
                scene,
                scene_key,
                known_box(body, fit.matrix),
                true_scale,
                name,
                sizing.said,
                job,
                by_person=by_person,
            )
            if not isinstance(instead, str):
                return instead
        out, relit = relit_or_plain(job, out, body, matrix, name)
        sizing = dataclasses.replace(sizing, relit=relit)
        picture = PIL.Image.fromarray(np.ascontiguousarray(out[:, :, ::-1]))
        return save_picture(picture, name), matrix, f"{fitted_how}, after: {why}", sizing
    pasted, _ = _pasted(own, body, scene, found.matrix, whole=True)
    out, matrix, sizing = _resized(
        photo_key,
        own,
        body,
        scene,
        pasted,
        found.matrix,
        true_scale,
        loose=False,
        by_person=by_person,
    )
    if sizing.said and sizing.warp is None and true_scale is not None:
        # Prototype (stand-in): as above, for a copy that lined up.
        instead = _end_over_stand_in(
            photo_key,
            own,
            body,
            scene,
            scene_key,
            known_box(body, found.matrix),
            true_scale,
            name,
            sizing.said,
            job,
            by_person=by_person,
        )
        if not isinstance(instead, str):
            return instead
    out, relit = relit_or_plain(job, out, body, matrix, name)
    sizing = dataclasses.replace(sizing, relit=relit)
    picture = PIL.Image.fromarray(np.ascontiguousarray(out[:, :, ::-1]))
    return save_picture(picture, name), matrix, how, sizing


# Prototype (stand-in): how a picture's product was found when the model's copy was covered and
# the real product pasted over it.
STAND_IN = "pasted over the picture model's copy as a stand-in"


def _stand_in_paste(
    photo_key: str,
    own: Pixels,
    soft: Pixels,
    body: Pixels,
    scene: Pixels,
    scene_key: str,
    locate: Locate | None,
    measure_person: MeasurePerson | None,
    mm: float | None,
    true_scale: float | None,
    *,
    by_person: bool = False,
) -> tuple[Pixels, stand_in.Pasted, str] | str:
    """The real product pasted over the model's copy (`stand_in.paste_over`): the picture,
    how, and the plain-words line for the agent; or why not. Size: by the person in the
    picture when one is measured and the product's real size is known, else `true_scale`
    (set by the person in this picture when `by_person`), else the copy's own size."""

    if locate is None:
        return "no finder to box the model's copy"
    try:
        box = locate(scene_key)
    except Exception as error:
        # Prototype (stand-in): a finder that fails keeps the drawing, never loses the picture.
        logger.exception("Stand-in finder failed")
        return f"the finder failed ({type(error).__name__})"
    if box is None:
        return "the finder didn't see the model's copy"
    longest_px = None
    if measure_person is not None and mm:
        scale_by = measure_person(scene_key)
        if isinstance(scale_by, body_measure.BodyScale):
            longest_px = mm / 10 * scale_by.per_cm
    if longest_px is None and by_person and true_scale is not None:
        longest_px = true_scale * _longest(body)
    done = stand_in.paste_over(
        own, soft, body, scene, box, true_longest_px=longest_px, true_scale=true_scale
    )
    if isinstance(done, str):
        return done
    ratio = done.copy_px / done.real_px
    said = (
        f"the model's copy didn't line up with the photo, so it was covered and the real "
        f"product pasted over it at {done.how}; the copy was {ratio:.2f} of that size"
        + (f" and turned {done.tilt:.0f} degrees" if done.tilt else "")
    )
    return done.pixels, done, said


@dataclass(frozen=True)
class Sizing:
    """What code did about a copy's size: the warp (centre x, centre y, scale, inner, outer)
    when it resized the picture, and in plain words."""

    warp: tuple[float, ...] | None = None
    said: str = ""
    # Prototype (relight): what the relight did, in plain words ("" when it didn't run).
    relit: str = ""


def _resized(
    photo_key: str,
    own: Pixels,
    body: Pixels,
    scene: Pixels,
    pasted: Pixels,
    matrix: Floats,
    true_scale: float | None,
    *,
    loose: bool,
    by_person: bool = False,
) -> tuple[Pixels, Floats, Sizing]:
    """`pasted` brought to the product's true size (`to_true_size`) when it is known."""
    if true_scale is None:
        return pasted, matrix, Sizing()
    soft, _ = product_cut_out.body_of(photo_key)
    sizing = to_true_size(
        own, soft, body, scene, pasted, matrix, true_scale, loose=loose, by_person=by_person
    )
    if sizing is None:
        return pasted, matrix, Sizing()
    if isinstance(sizing, str):
        return pasted, matrix, Sizing(said=sizing)
    out, sized, warp, said = sizing
    return out, sized, Sizing(warp, said)


def product_mask(photo: Pixels) -> Pixels:
    """0 or 255 for each pixel of a plain photo (BGR): 255 where it is product. The photo's own
    soft cast shadow, specks, and background the product encloses (inside a ring) are not."""
    background = _background_colour(photo)
    unlike = np.abs(photo.astype(np.float32) - background).max(axis=2) > BACKGROUND_DIFFERENCE
    # A cast shadow fades smoothly out of the background while a product's edge is sharp, so
    # everything reached from the photo's corners by small steps is background.
    height, width = photo.shape[:2]
    reached = np.zeros((height + 2, width + 2), np.uint8)
    blurred = cv2.GaussianBlur(photo, (0, 0), 1.0)
    step = (FLOOD_STEP,) * 3
    for x, y in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        if not reached[y + 1, x + 1]:
            flags = 4 | cv2.FLOODFILL_MASK_ONLY | (255 << 8)
            cv2.floodFill(blurred, reached, (x, y), (0, 0, 0), step, step, flags)
    unlike &= reached[1:-1, 1:-1] == 0
    mask = cv2.morphologyEx(
        unlike.astype(np.uint8) * 255, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)
    )
    count, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8))
    if count <= 1:
        return np.asarray(mask, np.uint8)
    areas = stats[1:, cv2.CC_STAT_AREA]
    kept = np.isin(labels, 1 + np.flatnonzero(areas > SPECK_SHARE * areas.max()))
    holes = (~kept).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(holes, connectivity=4)
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        enclosed = x > 0 and y > 0 and x + w < width and y + h < height
        if enclosed and area < SMALL_HOLE_SHARE * kept.size:
            kept[labels == label] = True
    return kept.astype(np.uint8) * 255


def _floats(values: object) -> Floats:
    return np.asarray(values, np.float32)


def _bgr(picture: PIL.Image.Image) -> Pixels:
    return np.ascontiguousarray(np.asarray(picture.convert("RGB"), np.uint8)[:, :, ::-1])


def _at(matrix: Floats, point: Floats) -> Floats:
    return np.asarray(matrix[:, :2] @ point + matrix[:, 2], np.float32)


def _background_colour(photo: Pixels) -> Floats:
    corners = photo[[0, 0, -1, -1], [0, -1, 0, -1]].astype(np.float32)
    return np.asarray(np.median(corners, axis=0), np.float32)


@dataclass(frozen=True)
class _Fit:
    """Photo pixels to frame pixels (a 2x3 matrix), the median distance in pixels between
    where it sends each matched photo point and where that point was found in the drawing, and
    how many matches the fit rests on."""

    matrix: Floats
    error: float
    points: int


def _line_up(photo: Pixels, mask: Pixels, scene: Pixels, start: Floats) -> _Fit | str:
    """Where the drawing's copy of the product lies, or why it can't be found."""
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
    where = _floats([point.pt for point in scene_points])
    sources: list[Sequence[float]] = []
    targets: list[Floats] = []
    for point, descriptor in zip(photo_points, photo_descriptors, strict=True):
        near = np.flatnonzero(np.linalg.norm(where - _at(coarse, _floats(point.pt)), axis=1) < NEAR)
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
    source_array, target_array = _floats(sources), _floats(targets)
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
    fitted = _floats(matrix)
    # Over every match, not just the fit's own points, so a copy the model drew bent or
    # stretched shows as a large error.
    errors = np.linalg.norm(source_array @ fitted[:, :2].T + fitted[:, 2] - target_array, axis=1)
    return _Fit(fitted, float(np.median(errors)), int(inliers.sum()))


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
    middle = _floats([photo.shape[1] / 2, photo.shape[0] / 2])
    centre = _at(start, middle)
    reach = SLIDE // COARSE
    best_score, best = -1.0, None
    for size in SIZES:
        scale = float(start[0, 0]) * size
        trial = _floats(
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
        _, score, _, at = cv2.minMaxLoc(scores)
        if score > best_score:
            best_score = score
            best = trial.copy()
            best[0, 2] += (at[0] + x0) * COARSE - left
            best[1, 2] += (at[1] + y0) * COARSE - top
    return best


def _pasted(
    photo: Pixels,
    mask: Pixels,
    scene: Pixels,
    matrix: Floats,
    *,
    whole: bool = False,
    agree: bool = True,
    light: Pixels | None = None,
) -> tuple[Pixels, float]:
    """The photo's product pixels laid over the drawing at `matrix`, shifted toward the
    drawing's light underneath; with the share of the product where the drawing was kept."""
    height, width = scene.shape[:2]
    scale = float(np.hypot(matrix[0, 0], matrix[1, 0]))
    photo = _clean_edge(photo, mask)
    # The edge is pulled in a pixel, then softened.
    inner = cv2.erode(mask, np.ones((3, 3), np.uint8))
    if scale < 0.7:
        # warpAffine samples without averaging, so a product laid much smaller is first shrunk with
        # averaging (photo and mask), and only then moved: no jagged outline or grain.
        photo = np.asarray(
            cv2.resize(photo, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), np.uint8
        )
        inner = np.asarray(
            cv2.resize(inner, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), np.uint8
        )
        matrix = _floats(np.hstack([matrix[:, :2] / scale, matrix[:, 2:]]))
    warped = cv2.warpAffine(photo, matrix, (width, height), flags=cv2.INTER_LANCZOS4)
    warped_mask = cv2.warpAffine(inner, matrix, (width, height), flags=cv2.INTER_LINEAR)
    # The soft edge is one photo pixel wide at most: a product shrunk from its photo is already
    # smoothed by the shrink, and a wider fade would spread its edge colour out as a pale glow.
    soft = max(EDGE_SOFT_LEAST, min(1.0, scale))
    alpha = (cv2.GaussianBlur(warped_mask, (0, 0), soft).astype(np.float32) / 255.0)[..., None]

    def low(values: Floats, spread: float) -> Floats:
        blurred = np.asarray(cv2.GaussianBlur(values, (0, 0), spread), np.float32)
        return blurred if blurred.ndim == 3 else blurred[..., None]

    spread = max(10.0, FRAME_WIDTH * LIGHT_SPREAD)
    weight = low(alpha, spread) + 1e-3
    # The light comes from `light` when given (the drawing before its copy was covered).
    scene_lab = cv2.cvtColor(scene if light is None else light, cv2.COLOR_BGR2LAB).astype(
        np.float32
    )
    photo_lab = cv2.cvtColor(warped, cv2.COLOR_BGR2LAB).astype(np.float32)
    shift = (low(scene_lab * alpha, spread) - low(photo_lab * alpha, spread)) / weight
    lit_lab = np.clip(photo_lab + LIGHT_STRENGTH * shift, 0, 255)
    lit = cv2.cvtColor(lit_lab.astype(np.uint8), cv2.COLOR_LAB2BGR).astype(np.float32)
    unlike = cv2.GaussianBlur(np.abs(lit_lab - scene_lab).mean(axis=2), (0, 0), AGREE_SPREAD)
    agreed = cv2.morphologyEx(
        (unlike < MOST_UNLIKE).astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8)
    )
    if not agree:
        # The real shape wins everywhere (a paste over a copy that doesn't line up).
        agreed = np.full_like(agreed, 255)
    kept = (cv2.GaussianBlur(agreed, (0, 0), 2.0).astype(np.float32) / 255.0)[..., None]
    product = alpha[..., 0] > 0.5
    drawn_share = float((kept[..., 0][product] < 0.5).mean()) if product.any() else 0.0
    alpha = alpha * kept
    out = lit * alpha + scene.astype(np.float32) * (1 - alpha)
    pasted = np.asarray(np.clip(out, 0, 255), np.uint8)
    if whole:
        # Slivers of the model's copy left beside the real body are filled from around it.
        pasted = _cover_slivers(pasted, scene, np.asarray(warped_mask, np.uint8))
    return pasted, drawn_share


# The cut-out's outermost photo pixels blend the product with what was behind it in the photo
# (skin in a worn photo, cloth or a hand): pasted, that shows as a thin dark or pink outline. In
# a band this many photo pixels inside the cut-out's edge, a pixel nearer in colour to what lies
# just outside the cut-out than to the product's own colours takes the nearest clean product
# pixel's colour, and so does every pixel outside it within EDGE_REACH: the soft edge (1 frame
# pixel blur, about 3 px reach), the Lanczos warp (4 photo pixels) and the shrink before a small
# paste all sample past the edge; at the largest enlargement seen (1.24x) that is about 7 photo
# pixels, so whatever is sampled there is product colour, never the photo's background.
EDGE_BAND = 4
# The softest edge a pasted product gets, in frame pixels (blur sigma), however small it is laid.
EDGE_SOFT_LEAST = 0.5
EDGE_REACH = 10


def _clean_edge(photo: Pixels, mask: Pixels) -> Pixels:
    """`photo` with the background colour taken out of the product's edge band."""
    product = (mask > 127).astype(np.uint8)
    cross = np.ones((2 * EDGE_BAND + 1,) * 2, np.uint8)
    core = cv2.erode(product, cross) > 0
    outside = (cv2.dilate(product, cross) > 0) & (product == 0)
    if not core.any() or not outside.any():
        return photo
    lab = cv2.cvtColor(photo, cv2.COLOR_BGR2LAB).astype(np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)

    def colours(where: npt.NDArray[np.bool_], count: int) -> Floats:
        sample = lab[where][:: max(1, int(where.sum()) // 20000)]
        count = min(count, len(sample))
        _, _, centres = cv2.kmeans(sample, count, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
        return _floats(centres)

    def nearest(values: Floats, centres: Floats) -> Floats:
        return _floats(np.min(np.linalg.norm(values[:, None, :] - centres[None], axis=2), axis=1))

    band = (product > 0) & ~core
    values = lab[band]
    behind = nearest(values, colours(outside, 4)) < nearest(values, colours(core, 6))
    dirty = np.zeros(band.shape, bool)
    dirty[band] = behind
    # Past the edge too, as far as the warp and the soft edge can sample the photo.
    reach = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * EDGE_REACH + 1,) * 2)
    dirty |= (cv2.dilate(product, reach) > 0) & (product == 0)
    _, labels = cv2.distanceTransformWithLabels(
        np.asarray(~core, np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL
    )
    ys, xs = np.nonzero(core)
    # Each core pixel has its own label, in scan order, numbered from 1.
    order = np.zeros(int(labels.max()) + 1, np.int64)
    order[labels[ys, xs]] = np.arange(len(ys))
    taken = order[labels[dirty]]
    cleaned = photo.copy()
    cleaned[dirty] = photo[ys[taken], xs[taken]]
    return cleaned


# The model's copy is looked for this far around the real body, as a share of its longer side.
SLIVER_REACH = 0.08


def _cover_slivers(pasted: Pixels, scene: Pixels, real: Pixels) -> Pixels:
    """Where the model's copy of the product sticks out past the pasted real body (it drew a
    part a little elsewhere), that thin ring is filled from the picture around it, so no double
    edge is left. The model's copy is found by the cut-out model on the drawing."""
    body = real > 127
    if not body.any():
        return pasted
    ys, xs = np.nonzero(body)
    side = max(int(xs.max() - xs.min()), int(ys.max() - ys.min())) + 1
    reach = max(3, round(side * SLIVER_REACH))
    height, width = scene.shape[:2]
    x0, x1 = max(0, int(xs.min()) - 2 * reach), min(width, int(xs.max()) + 2 * reach)
    y0, y1 = max(0, int(ys.min()) - 2 * reach), min(height, int(ys.max()) + 2 * reach)
    try:
        crop = PIL.Image.fromarray(np.ascontiguousarray(scene[y0:y1, x0:x1, ::-1]))
        copy = np.zeros(body.shape, bool)
        copy[y0:y1, x0:x1] = product_cut_out.run(crop) > product_cut_out.SOLID
    except Exception:
        return pasted
    near = cv2.dilate(body.astype(np.uint8), np.ones((2 * reach + 1,) * 2, np.uint8)) > 0
    kept_real = cv2.dilate(body.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    # A part of the copy that runs on out of reach (a chain, a cord) is not a sliver.
    outside = copy & ~near
    parts = (copy & ~kept_real).astype(np.uint8)
    count, labels = cv2.connectedComponents(parts)
    running = np.unique(labels[cv2.dilate(outside.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0])
    slivers = ((labels > 0) & ~np.isin(labels, running) & near).astype(np.uint8)
    if not slivers.any():
        return pasted
    grown = np.asarray(cv2.dilate(slivers, np.ones((3, 3), np.uint8)), np.uint8)
    slivers = grown & (~body).astype(np.uint8)
    return np.asarray(cv2.inpaint(pasted, slivers * 255, 5, cv2.INPAINT_TELEA), np.uint8)


# Prototype: a copy found but not lined up inside the limit (the model moved its parts a little)
# still gets the real product, at the best same-shape fit, with the copy's leftover covered.
LOOSE_RATIO = 0.85
LOOSE_THRESHOLD = 6.0
LOOSE_LEAST_POINTS = 8
# Enlarged cut for a loose match: about this many pixels on its longer side.
LOOSE_CUT_SIDE = 1000
# Around the real body, the copy's leftover is looked for this far (share of the body's height).
LEFTOVER_REACH = 0.12
# A pixel is the copy's when it differs this much (Lab) from the surroundings' median and is
# this close to one of the product's own colours.
LEFTOVER_FROM_SURROUNDINGS = 12.0
LEFTOVER_PRODUCT_COLOUR = 28.0
# The found leftover is grown by this share of the body's height (its soft edge), at least 2 px.
LEFTOVER_GROW = 0.02
# A leftover larger than this share of the real body's area is not covered (the cover would show),
# unless it is only a thin rim: most of it within MOST_RIM frame pixels of the real body. A small
# soft copy drawn a little larger leaves such a rim (a 38 px cross: 76% of its area, 4.8 px
# thick); a rim that thin is covered from right beside it.
MOST_LEFTOVER_SHARE = 0.5
# Pieces of leftover not touching the real body and smaller than this share of its area are
# taken as the surface's texture (a pendant on freckled skin: 60% leftover, most of it specks).
LEFTOVER_SPECK_SHARE = 0.03
MOST_RIM = 6.0
RIM_SHARE = 95


def _loose_match(photo: Pixels, body: Pixels, scene: Pixels) -> _Fit | None:
    sift = cv2.SIFT.create(nfeatures=MOST_SIFT_POINTS, contrastThreshold=SIFT_CONTRAST)
    photo_points, photo_descriptors = sift.detectAndCompute(
        cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY), (body > 127).astype(np.uint8) * 255
    )
    scene_points, scene_descriptors = sift.detectAndCompute(
        cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY), None
    )
    if photo_descriptors is None or scene_descriptors is None or len(scene_points) < 2:
        return None
    pairs = cv2.BFMatcher().knnMatch(photo_descriptors, scene_descriptors, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < LOOSE_RATIO * p[1].distance]
    if len(good) < LOOSE_LEAST_POINTS:
        return None
    sources = _floats([photo_points[m.queryIdx].pt for m in good])
    targets = _floats([scene_points[m.trainIdx].pt for m in good])
    matrix, inliers = cv2.estimateAffinePartial2D(
        sources,
        targets,
        method=cv2.RANSAC,
        ransacReprojThreshold=LOOSE_THRESHOLD,
        maxIters=20000,
        confidence=0.999,
    )
    if matrix is None or inliers is None or int(inliers.sum()) < LOOSE_LEAST_POINTS:
        return None
    fitted = _floats(matrix)
    kept = inliers.ravel() > 0
    errors = np.linalg.norm(sources[kept] @ fitted[:, :2].T + fitted[:, 2] - targets[kept], axis=1)
    return _Fit(fitted, float(np.median(errors)), int(kept.sum()))


def loose_insane(photo: Pixels, body: Pixels, scene: Pixels, start: Floats, fit: _Fit) -> str:
    """Why a loose same-shape fit is no fit, or "": a size far from where the product was laid
    (outside the sizes the look search tries; a few chance matches on a pendant's tip gave
    0.01-0.02 of it, a speck called lined up) or a copy left reaching past it (the copy is
    bigger than the fit)."""
    size = float(np.hypot(fit.matrix[0, 0], fit.matrix[1, 0])) / float(start[0, 0])
    if not SHAPE_SIZES.min() <= size <= SHAPE_SIZES.max():
        return f"was {size:.2f} of the laid size"
    past, _ = copy_past(photo, body, scene, fit.matrix)
    left, top, right, bottom = box_in_frame(body, fit.matrix)
    allowed = max(WHOLE_COPY_LEAST_PX, WHOLE_COPY_SHARE * max(right - left, bottom - top))
    if past > allowed:
        return f"left the copy reaching {past:.0f} px past it"
    return ""


def loose_fit(
    photo: Pixels, body: Pixels, scene: Pixels, start: Floats, near: Floats | None
) -> _Fit | None:
    """The best same-shape fit (shift, turn, one scale) of the photo's product body onto a
    drawn copy that doesn't line up tightly: on an enlarged cut around where it was found or
    laid, else over the whole frame. None when no copy is found."""
    height, width = scene.shape[:2]
    tries: list[_Fit] = []
    for guess in (near, start):
        if guess is None:
            continue
        left, top, right, bottom = box_in_frame(body, guess)
        side = 2 * max(right - left, bottom - top)
        middle_x, middle_y = (left + right) / 2, (top + bottom) / 2
        x0, y0 = max(0, round(middle_x - side / 2)), max(0, round(middle_y - side / 2))
        x1, y1 = min(width, round(middle_x + side / 2)), min(height, round(middle_y + side / 2))
        if x1 - x0 < 16 or y1 - y0 < 16:
            continue
        times = min(MOST_ENLARGE, max(1.0, LOOSE_CUT_SIDE / max(x1 - x0, y1 - y0)))
        cut = cv2.resize(
            scene[y0:y1, x0:x1], None, fx=times, fy=times, interpolation=cv2.INTER_CUBIC
        )
        found = _loose_match(photo, body, np.ascontiguousarray(cut))
        if found is not None:
            back = _floats(
                np.hstack(
                    [found.matrix[:, :2] / times, (found.matrix[:, 2] / times + [x0, y0])[:, None]]
                )
            )
            tries.append(_Fit(back, found.error / times, found.points))
    whole = _loose_match(photo, body, scene)
    if whole is not None:
        tries.append(whole)
    return max(tries, key=lambda fit: fit.points) if tries else None


def _leftover(scene: Pixels, photo: Pixels, body: Pixels, real: Pixels) -> Pixels:
    """Pixels of the model's copy left beside the pasted real body (`real`, frame mask): near
    it, unlike the surroundings and like one of the product's own colours; a part running on
    out of reach (a chain) is left."""
    ys, xs = np.nonzero(real)
    reach = max(3, round((ys.max() - ys.min()) * LEFTOVER_REACH))
    disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1,) * 2)
    near = cv2.dilate(real, disk) > 0
    wider = cv2.dilate(near.astype(np.uint8), disk) > 0
    ring = wider & ~near
    lab = cv2.cvtColor(scene, cv2.COLOR_BGR2LAB).astype(np.float32)
    surroundings = np.median(lab[ring], axis=0)
    unlike = np.linalg.norm(lab - surroundings, axis=2) > LEFTOVER_FROM_SURROUNDINGS
    own = cv2.cvtColor(photo, cv2.COLOR_BGR2LAB).astype(np.float32)[body > 127]
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    sample = own[:: max(1, len(own) // 20000)]
    _, _, centres = cv2.kmeans(sample, 8, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
    nearest = np.min(np.linalg.norm(lab[wider][:, None, :] - centres[None, :, :], axis=2), axis=1)
    like = np.zeros(real.shape, bool)
    like[wider] = nearest < LEFTOVER_PRODUCT_COLOUR
    copy = (unlike & like & wider & (real == 0)).astype(np.uint8)
    count, labels = cv2.connectedComponents(copy)
    running = np.unique(labels[copy.astype(bool) & ~near])
    kept = (labels > 0) & ~np.isin(labels, running)
    # A small speck apart from the real body is the skin's or cloth's own texture (freckles,
    # dark pores read as the product's dark reflections), not the copy: left as it is.
    touching = np.unique(labels[cv2.dilate(real, np.ones((5, 5), np.uint8)) > 0])
    sizes = np.bincount(labels.ravel(), minlength=count)
    specks = np.nonzero(sizes < LEFTOVER_SPECK_SHARE * float(real.sum()))[0]
    kept &= ~(np.isin(labels, specks) & ~np.isin(labels, touching))
    grow = max(2, round((ys.max() - ys.min()) * LEFTOVER_GROW))
    grown = (
        cv2.dilate(
            kept.astype(np.uint8),
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1,) * 2),
        )
        > 0
    )
    return np.asarray(grown & (real == 0), np.uint8)


# A visible piece of the cover is copied from a patch of the same surface nearby, its weave or
# grain lined up with the pixels around the piece, then shaded to the light there. Searched this
# many times the piece's size away (at least COVER_LEAST_REACH px); compared over a ring this wide.
COVER_REACH = 3
COVER_LEAST_REACH = 40
COVER_RING = 6
# Shading (light and colour) is taken from the smooth fill at this blur; finer detail is the
# donor patch's own.
COVER_SHADE_BLUR = 4.0
# The piece's outer pixels blend into the surface beside it over this many pixels.
COVER_FEATHER = 2.0
# The real body's soft edge lets this many pixels of what lies under it show: the texture
# reaches this far under it.
COVER_UNDER_EDGE = 3


def _smoothed(scene: Pixels, hole: Pixels, keep_off: Pixels) -> Pixels:
    """The cover on a smooth surface: `hole` filled from the picture around it, with the grain
    of a nearby patch added back so skin or cloth doesn't go flat; `keep_off` (the real body
    and the hole) is never a donor."""
    filled = cv2.inpaint(scene, hole * 255, 5, cv2.INPAINT_TELEA).astype(np.float32)
    grain = scene.astype(np.float32) - cv2.GaussianBlur(scene, (0, 0), 1.5).astype(np.float32)
    ys, xs = np.nonzero(hole)
    span = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
    blocked = cv2.dilate(np.maximum(keep_off, hole), np.ones((7, 7), np.uint8)) > 0
    height, width = hole.shape
    best, best_bad = None, None
    for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (-1, -1), (1, -1), (-1, 1)):
        oy, ox = dy * span, dx * span
        sy, sx = np.clip(ys + oy, 0, height - 1), np.clip(xs + ox, 0, width - 1)
        bad = int(blocked[sy, sx].sum())
        if best_bad is None or bad < best_bad:
            best, best_bad = (sy, sx), bad
    out = filled.copy()
    if best is not None:
        sy, sx = best
        out[ys, xs] = filled[ys, xs] + grain[sy, sx]
    return np.asarray(np.clip(out, 0, 255), np.uint8)


# Prototype: the surface around a copy's leftover counts as textured (weave, knit, grain that
# a smooth fill turns into streaks) when the mean size of its fine detail (the picture less a
# blur of TEXTURE_BLUR) over a ring TEXTURE_RING_FROM to TEXTURE_RING_TO px outside the cover is
# at least TEXTURE_LEAST grey levels; then the cover copies a patch of the surface, else the
# smooth fill stays. Measured: woven linen 6.1; skin, plain knit and box card 1.8 to 2.9.
TEXTURE_BLUR = 1.5
TEXTURE_RING_FROM = 3
TEXTURE_RING_TO = 16
TEXTURE_LEAST = 4.5


def textured(scene: Pixels, hole: Pixels, keep_off: Pixels) -> bool:
    """Whether the surface around the cover (`hole`, beside `keep_off`) is textured."""
    taken = (np.maximum(keep_off, hole) > 0).astype(np.uint8)

    def disk(radius: int) -> Pixels:
        return np.asarray(
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2), np.uint8
        )

    ring = (cv2.dilate(taken, disk(TEXTURE_RING_TO)) > 0) & (
        cv2.dilate(taken, disk(TEXTURE_RING_FROM)) == 0
    )
    if not ring.any():
        return False
    grey = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY).astype(np.float32)
    detail = grey - cv2.GaussianBlur(grey, (0, 0), TEXTURE_BLUR)
    return float(np.abs(detail[ring]).mean()) >= TEXTURE_LEAST


def _covered(scene: Pixels, hole: Pixels, keep_off: Pixels) -> Pixels | None:
    """`hole` covered with the surface around it: under `keep_off` (the real body, pasted over
    it later) a smooth fill; each visible piece copied from a nearby patch of the same surface
    whose texture lines up with the ring around the piece, shaded like the smooth fill. None
    when a visible piece has no clean patch near it (a smear would show)."""
    filled = cv2.inpaint(scene, hole * 255, 5, cv2.INPAINT_TELEA).astype(np.float32)
    edge = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * COVER_UNDER_EDGE + 1,) * 2)
    visible = (hole > 0) & (cv2.erode(keep_off, edge) == 0)
    if not visible.any():
        return np.asarray(np.clip(filled, 0, 255), np.uint8)
    source = scene.astype(np.float32)
    detail = source - cv2.GaussianBlur(source, (0, 0), COVER_SHADE_BLUR)
    shade = cv2.GaussianBlur(filled, (0, 0), COVER_SHADE_BLUR)
    taken = (np.maximum(keep_off, hole) > 0).astype(np.uint8)
    blocked = cv2.dilate(taken, np.ones((3, 3), np.uint8)).astype(np.float32)
    height, width = hole.shape
    out = filled.copy()
    ring_disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * COVER_RING + 1,) * 2)
    count, labels = cv2.connectedComponents(visible.astype(np.uint8), connectivity=8)
    for label in range(1, count):
        piece = (labels == label).astype(np.uint8)
        ys, xs = np.nonzero(piece)
        top = max(0, int(ys.min()) - COVER_RING)
        bottom = min(height, int(ys.max()) + COVER_RING + 1)
        left = max(0, int(xs.min()) - COVER_RING)
        right = min(width, int(xs.max()) + COVER_RING + 1)
        box_piece = piece[top:bottom, left:right]
        ring = (cv2.dilate(box_piece, ring_disk) > 0) & (taken[top:bottom, left:right] == 0)
        used = ((box_piece > 0) | ring).astype(np.float32)
        span = max(bottom - top, right - left)
        reach = max(COVER_LEAST_REACH, COVER_REACH * span)
        y0, y1 = max(0, top - reach), min(height, bottom + reach)
        x0, x1 = max(0, left - reach), min(width, right + reach)
        if y1 - y0 < bottom - top + 1 or x1 - x0 < right - left + 1:
            return None
        window = np.ascontiguousarray(detail[y0:y1, x0:x1])
        if ring.any():
            template = np.ascontiguousarray(detail[top:bottom, left:right])
            mask = np.ascontiguousarray(np.repeat(ring.astype(np.float32)[:, :, None], 3, axis=2))
            # Correlation, not difference: a flat patch would beat a textured one whose weave is
            # a little off, and a flat cover is the smear this replaces.
            likeness = cv2.matchTemplate(window, template, cv2.TM_CCORR_NORMED, mask=mask)
            cost = 1.0 - np.nan_to_num(likeness, nan=-1.0)
        else:
            # A piece closed in by the product (a gap between its parts) has no surface around
            # it to line up with: the nearest clean patch is taken.
            rows = np.arange(y1 - y0 - (bottom - top) + 1, dtype=np.float32) + y0 - top
            cols = np.arange(x1 - x0 - (right - left) + 1, dtype=np.float32) + x0 - left
            cost = rows[:, None] ** 2 + cols[None, :] ** 2
        overlap = cv2.matchTemplate(np.ascontiguousarray(blocked[y0:y1, x0:x1]), used, cv2.TM_CCORR)
        cost[overlap > 0.5] = np.inf
        if not np.isfinite(cost).any():
            return None
        dy, dx = np.unravel_index(int(np.argmin(cost)), cost.shape)
        sy, sx = y0 + int(dy), x0 + int(dx)
        patch = detail[sy : sy + bottom - top, sx : sx + right - left]
        made = shade[top:bottom, left:right] + patch
        # Distance from the surface left as it is (not from the product's side).
        kept = (taken[top:bottom, left:right] == 0) & (box_piece == 0)
        inside = cv2.distanceTransform((~kept).astype(np.uint8), cv2.DIST_L2, 3)
        weight = np.clip(inside / COVER_FEATHER, 0.0, 1.0)[:, :, None]
        here = out[top:bottom, left:right]
        blend = weight * made + (1 - weight) * source[top:bottom, left:right]
        out[top:bottom, left:right] = np.where(box_piece[:, :, None] > 0, blend, here)
    return np.asarray(np.clip(out, 0, 255), np.uint8)


def _rim(hole: Pixels, real: Pixels) -> float:
    """How far the leftover reaches out from the real body (frame pixels, RIM_SHARE
    percentile)."""
    if not hole.any():
        return 0.0
    away = cv2.distanceTransform((real == 0).astype(np.uint8), cv2.DIST_L2, 3)
    return float(np.percentile(away[hole > 0], RIM_SHARE))


def paste_anyway(
    photo: Pixels, body: Pixels, scene: Pixels, matrix: Floats
) -> tuple[Pixels | None, float]:
    """The real product pasted at a loose same-shape fit, the real shape winning over the
    copy's everywhere, and the copy's leftover beside it covered: the picture and the
    leftover's area as a share of the real body's. No picture when the leftover is over
    MOST_LEFTOVER_SHARE and thicker than a MOST_RIM rim."""
    height, width = scene.shape[:2]
    real = (cv2.warpAffine(body, matrix, (width, height), flags=cv2.INTER_LINEAR) > 127).astype(
        np.uint8
    )
    if not real.any():
        return None, 1.0
    hole = _leftover(scene, photo, body, real)
    share = float(hole.sum()) / float(real.sum())
    if share > MOST_LEFTOVER_SHARE and _rim(hole, real) > MOST_RIM:
        return None, share
    # The fill is drawn from outside only: the copy under the real body is no source for it.
    clean: Pixels | None = scene
    if hole.any():
        cover = _covered if textured(scene, hole | real, real) else _smoothed
        clean = cover(scene, hole | real, real)
    if clean is None:
        return None, share
    pasted, _ = _pasted(photo, body, clean, matrix, agree=False, light=scene)
    return pasted, share


# Prototype (real product in scene): a small, plain product (a smooth pendant 30-70 px tall in
# the frame) gives no matching points at all, so the copy is lined up by its shape instead.
# Evidence, one cross chat (5 pictures): the model drew its copy at 0.6-0.75 of the laid size and
# up to 500 px from where it was laid; the photo's look matched the copy at 0.77-0.87 and nothing
# else in those frames above 0.59.
SHAPE_SIZES = np.arange(0.4, 1.61, 0.05)
# The best places the look search gives, each lined up by shape; the best kept.
SHAPE_TRIES = 3
# Around a place, the outline is tried at these sizes of it and turns (degrees).
SHAPE_NEAR_SIZES = np.arange(0.85, 1.16, 0.03)
SHAPE_TURNS = range(-12, 13, 2)
# The drawing around a place is enlarged so the product is about this many pixels across.
SHAPE_DETAIL = 200
# Edges in the drawing (Canny on a lightly blurred grey copy).
SHAPE_EDGE_LOW, SHAPE_EDGE_HIGH = 20, 60
# An outline point farther than this from any edge counts as this far.
SHAPE_FARTHEST = 10.0
# Accepted when the outline lies on the drawing's edges this close on average (frame pixels;
# the copies measured 0.23-0.60, wrong places 0.66 and more) and this share of the real
# product's area, less its outermost pixel, falls on the copy's pixels (copies 0.93-1.00 over two
# cross chats; wrong places 0.58 at most, or 0.90 when 2 px or more off the edges).
SHAPE_MOST_OFF = 1.0
SHAPE_LEAST_COVER = 0.85


def _outline(body: Pixels) -> Floats:
    mask = (body > 127).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    return _floats(np.vstack([contour[:, 0, :] for contour in contours]))


def _look_places(
    photo: Pixels, body: Pixels, scene: Pixels, start: Floats
) -> list[tuple[float, float, float]]:
    """The best places (scale, middle x, middle y) of the photo's product over the whole
    drawing by its look, at SHAPE_SIZES of where it was laid, best first."""
    ys, xs = np.nonzero(body > 127)
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
    part = cv2.cvtColor(photo[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    part_mask = np.asarray((body[y0:y1, x0:x1] > 127) * 255, np.uint8)
    found: list[tuple[float, float, float, float]] = []
    for size in SHAPE_SIZES:
        scale = float(start[0, 0]) * size
        width, height = max(8, round((x1 - x0) * scale)), max(8, round((y1 - y0) * scale))
        if height >= gray.shape[0] or width >= gray.shape[1]:
            continue
        template = cv2.resize(part, (width, height), interpolation=cv2.INTER_AREA)
        template_mask = cv2.resize(part_mask, (width, height), interpolation=cv2.INTER_AREA)
        if template.std() < 1:
            continue
        scores = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED, mask=template_mask)
        scores[~np.isfinite(scores)] = -1
        for _ in range(SHAPE_TRIES):
            _, score, _, at = cv2.minMaxLoc(scores)
            found.append((score, scale, at[0] + width / 2, at[1] + height / 2))
            cv2.rectangle(
                scores, (at[0] - width, at[1] - height), (at[0] + width, at[1] + height), -1, -1
            )
    found.sort(reverse=True)
    kept: list[tuple[float, float, float, float]] = []
    for each in found:
        apart = max(x1 - x0, y1 - y0) * each[1]
        if all(np.hypot(each[2] - k[2], each[3] - k[3]) > apart for k in kept):
            kept.append(each)
        if len(kept) == SHAPE_TRIES:
            break
    return [(scale, x, y) for _, scale, x, y in kept]


def _outline_fit(
    outline: Floats, body: Pixels, scene: Pixels, scale: float, x: float, y: float
) -> tuple[Floats, float]:
    """The outline's best shift, size and turn on the drawing's edges around (x, y): the fit
    (photo to frame pixels) and the outline's mean distance to the edges in frame pixels."""
    ys, xs = np.nonzero(body > 127)
    side = max(xs.max() - xs.min(), ys.max() - ys.min()) * scale
    height, width = scene.shape[:2]
    x0, y0 = int(max(0, x - side)), int(max(0, y - side))
    x1, y1 = int(min(width, x + side)), int(min(height, y + side))
    times = max(1.0, min(MOST_ENLARGE, SHAPE_DETAIL / max(side, 1.0)))
    cut = cv2.resize(scene[y0:y1, x0:x1], None, fx=times, fy=times, interpolation=cv2.INTER_CUBIC)
    gray = cv2.GaussianBlur(cv2.cvtColor(cut, cv2.COLOR_BGR2GRAY), (0, 0), 1.0)
    edges = cv2.Canny(gray, SHAPE_EDGE_LOW, SHAPE_EDGE_HIGH)
    distance = np.minimum(
        cv2.distanceTransform((edges == 0).astype(np.uint8), cv2.DIST_L2, 3), SHAPE_FARTHEST
    ).astype(np.float32)
    middle = outline.mean(axis=0)
    best_off, best = float("inf"), _floats([[scale, 0, x], [0, scale, y]])
    for size in SHAPE_NEAR_SIZES:
        for turn in SHAPE_TURNS:
            angle = np.deg2rad(turn)
            turned = _floats([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]) * (
                scale * size * times
            )
            moved = (outline - middle) @ turned.T
            corner = np.floor(moved.min(axis=0)).astype(int)
            spots = np.round(moved - corner).astype(int)
            rows, cols = spots[:, 1].max() + 1, spots[:, 0].max() + 1
            if rows >= distance.shape[0] or cols >= distance.shape[1]:
                continue
            template = np.zeros((rows, cols), np.float32)
            template[spots[:, 1], spots[:, 0]] = 1
            costs = cv2.matchTemplate(distance, template, cv2.TM_CCORR) / template.sum()
            off, _, at, _ = cv2.minMaxLoc(costs)
            off /= times
            if off < best_off:
                shift = -(middle @ turned.T) - corner + _floats(at)
                in_cut = np.vstack([np.hstack([turned, shift[:, None]]), [0, 0, 1]])
                to_frame = _floats([[1 / times, 0, x0], [0, 1 / times, y0], [0, 0, 1]])
                best_off, best = off, _floats((to_frame @ in_cut)[:2])
    return best, best_off


def _copy_cover(photo: Pixels, body: Pixels, scene: Pixels, matrix: Floats) -> float:
    """The share of the real product's area, laid at `matrix`, that falls on pixels unlike
    the drawing around it and like one of the product's own colours (the model's copy)."""
    height, width = scene.shape[:2]
    real = cv2.warpAffine(body, matrix, (width, height), flags=cv2.INTER_LINEAR) > 127
    if not real.any():
        return 0.0
    ys, _ = np.nonzero(real)
    reach = max(3, (int(ys.max()) - int(ys.min())) // 4)
    disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1,) * 2)
    ring = (cv2.dilate(real.astype(np.uint8), disk) > 0) & ~real
    lab = cv2.cvtColor(scene, cv2.COLOR_BGR2LAB).astype(np.float32)
    surroundings = np.median(lab[ring], axis=0)
    # Measured on the body less its outermost frame pixel: a copy drawn a pixel smaller leaves
    # that edge on the skin or cloth, a large share of a product only 20-40 px tall.
    core = cv2.erode(real.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    inside = lab[core if core.any() else real]
    unlike = np.linalg.norm(inside - surroundings, axis=1) > LEFTOVER_FROM_SURROUNDINGS
    own = cv2.cvtColor(photo, cv2.COLOR_BGR2LAB).astype(np.float32)[body > 127]
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    sample = own[:: max(1, len(own) // 20000)]
    _, _, centres = cv2.kmeans(sample, 6, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
    nearest = np.min(np.linalg.norm(inside[:, None, :] - centres[None, :, :], axis=2), axis=1)
    return float((unlike & (nearest < LEFTOVER_PRODUCT_COLOUR)).mean())


# Prototype (real product in scene): finds the box (shares of the frame) of the model's copy in
# a drawing, given the drawing's file key; None when it finds none.
Locate = Callable[[str], tuple[float, float, float, float] | None]
# Measures the person in a picture (its key): their scale, why it can't be measured, or None
# when no person wears or holds the product.
MeasurePerson = Callable[[str], "body_measure.BodyScale | str | None"]

ABOUT_RIGHT = "the product is about its real size next to the person as drawn"
# When the copy can't be found by points or by look over the whole drawing (a small copy drawn
# far from where it was laid, or at a size the look search doesn't try: one cross copy at 0.2 of
# its laid size and 230 px away, one pendant at 1.3 and 250 px away), the vision finder boxes
# it and the outline is fitted there only, at these sizes of the size the box implies (its box
# leaves out a chain or bail the cut-out body may keep).
BOXED_SIZES = np.arange(0.6, 1.45, 0.1)
# The fitted body's middle must lie inside the finder's box grown by this share of its side.
BOXED_MARGIN = 0.25


# Prototype (an outline fit covers the whole copy): at 10-20 px a real product fitted smaller
# inside the model's bigger copy also lies on the copy's edges and colour, so the copy is seen
# and the real pixels hide inside it. A fit may leave at most this much of the copy (its solid
# part; strands of a few pixels don't count) past the fitted body: this share of the body's
# longer side, or WHOLE_COPY_LEAST_PX when that is more.
WHOLE_COPY_SHARE = 0.12
WHOLE_COPY_LEAST_PX = 3.0


def copy_past(
    photo: Pixels, body: Pixels, scene: Pixels, matrix: Floats
) -> tuple[float, tuple[int, int, int, int] | None]:
    """How far (frame pixels) the solid part of the drawing's copy under the real product laid
    at `matrix` reaches past the product's box, on its worst side, and that copy's box (left,
    top, right, bottom); (0, None) when no copy is seen there."""
    height, width = scene.shape[:2]
    left, top, right, bottom = box_in_frame(body, matrix)
    side = max(right - left, bottom - top, 1)
    x0, y0 = max(0, left - side), max(0, top - side)
    x1, y1 = min(width, right + side), min(height, bottom + side)
    real = cv2.warpAffine(body, matrix, (width, height), flags=cv2.INTER_LINEAR)[y0:y1, x0:x1] > 127
    if not real.any():
        return 0.0, None
    lab = cv2.cvtColor(scene[y0:y1, x0:x1], cv2.COLOR_BGR2LAB).astype(np.float32)
    edge = np.ones(real.shape, bool)
    edge[2:-2, 2:-2] = False
    surroundings = np.median(lab[edge], axis=0)
    # The copy's colour is the drawing's under the fitted body (the fit sits on the copy): a
    # pixel is copy when it is nearer that colour than the surroundings' and unlike them.
    core = cv2.erode(real.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    copy_colour = np.median(lab[core if core.any() else real], axis=0)
    to_copy = np.linalg.norm(lab - copy_colour, axis=2)
    to_surroundings = np.linalg.norm(lab - surroundings, axis=2)
    copy = ((to_copy < to_surroundings) & (to_surroundings > LEFTOVER_FROM_SURROUNDINGS)).astype(
        np.uint8
    )
    # Strands (a chain, a cord) are thin: opened away, the solid copy stays.
    short = min(right - left, bottom - top)
    k = max(2, round(0.08 * short))
    solid = cv2.morphologyEx(copy, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    count, labels = cv2.connectedComponents(solid)
    touching = {int(v) for v in np.unique(labels[real & (solid > 0)]) if v}
    if not touching:
        return 0.0, None
    ys, xs = np.nonzero(np.isin(labels, list(touching)))
    rys, rxs = np.nonzero(real)
    past = max(
        int(rxs.min() - xs.min()),
        int(xs.max() - rxs.max()),
        int(rys.min() - ys.min()),
        int(ys.max() - rys.max()),
        0,
    )
    copy_box = (
        x0 + int(xs.min()),
        y0 + int(ys.min()),
        x0 + int(xs.max()) + 1,
        y0 + int(ys.max()) + 1,
    )
    return float(past), copy_box


def _covering(
    photo: Pixels,
    body: Pixels,
    scene: Pixels,
    outline: Floats,
    good: list[tuple[Floats, float, float]],
) -> _Fit | str:
    """Of the outline fits that pass, the closest one that covers the whole copy; else the
    outline fitted again at the size and place of the copy it lay inside, when that passes;
    else why not."""
    ys, xs = np.nonzero(body > 127)
    body_w, body_h = float(xs.max() - xs.min() + 1), float(ys.max() - ys.min() + 1)
    worst = 0.0
    for matrix, off, _ in sorted(good, key=lambda t: t[1]):
        left, top, right, bottom = box_in_frame(body, matrix)
        allowed = max(WHOLE_COPY_LEAST_PX, WHOLE_COPY_SHARE * max(right - left, bottom - top))
        past, copy_box = copy_past(photo, body, scene, matrix)
        if past <= allowed or copy_box is None:
            return _Fit(matrix, off, len(outline))
        worst = max(worst, past)
        cl, ct, cr, cb = copy_box
        scale = max((cr - cl) / body_w, (cb - ct) / body_h)
        again, again_off = _outline_fit(outline, body, scene, scale, (cl + cr) / 2, (ct + cb) / 2)
        if again_off > SHAPE_MOST_OFF or _copy_cover(photo, body, scene, again) < SHAPE_LEAST_COVER:
            continue
        a_left, a_top, a_right, a_bottom = box_in_frame(body, again)
        allowed = max(
            WHOLE_COPY_LEAST_PX, WHOLE_COPY_SHARE * max(a_right - a_left, a_bottom - a_top)
        )
        if copy_past(photo, body, scene, again)[0] <= allowed:
            return _Fit(again, again_off, len(outline))
    return (
        f"its outline fitted only inside a bigger copy ({worst:.0f} px of the copy past it), "
        "and no fit covered the whole copy"
    )


def boxed_fit(
    photo: Pixels, body: Pixels, scene: Pixels, box: tuple[float, float, float, float]
) -> _Fit | str:
    """The outline lined up on the drawing's edges inside `box` (shares of the frame: left,
    top, right, bottom), where the vision finder saw the model's copy; accepted on the same
    terms as `shape_fit`, counting the copy's pixels there. The fit, or why not."""
    height, width = scene.shape[:2]
    left, top, right, bottom = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    middle_x, middle_y = (left + right) / 2, (top + bottom) / 2
    ys, xs = np.nonzero(body > 127)
    body_side = float(max(xs.max() - xs.min(), ys.max() - ys.min()) + 1)
    side = max(right - left, bottom - top, 2.0)
    grow = BOXED_MARGIN * side
    outline = _outline(body)
    tried: list[tuple[Floats, float, float]] = []
    for size in BOXED_SIZES:
        matrix, off = _outline_fit(
            outline, body, scene, side / body_side * size, middle_x, middle_y
        )
        x0, y0, x1, y1 = box_in_frame(body, matrix)
        fitted_x, fitted_y = (x0 + x1) / 2, (y0 + y1) / 2
        if not (
            left - grow <= fitted_x <= right + grow and top - grow <= fitted_y <= bottom + grow
        ):
            continue
        tried.append((matrix, off, _copy_cover(photo, body, scene, matrix)))
    good = [t for t in tried if t[1] <= SHAPE_MOST_OFF and t[2] >= SHAPE_LEAST_COVER]
    if good:
        return _covering(photo, body, scene, outline, good)
    if not tried:
        return "in the box where the copy was seen, no outline fit stayed inside it"
    _, off, cover = min(tried, key=lambda t: t[1])
    return (
        f"in the box where the copy was seen, the closest outline was {off:.1f} px off the "
        f"drawing's edges and {cover:.0%} of it on the copy"
    )


def shape_or_boxed_fit(
    photo: Pixels,
    body: Pixels,
    scene: Pixels,
    start: Floats,
    locate: Locate | None,
    scene_key: str,
) -> tuple[_Fit, str] | str:
    """`shape_fit`; when it finds nothing and a finder is given, `boxed_fit` inside the box
    the finder gives for the drawing at `scene_key`. The fit and how, or why not."""
    shaped = shape_fit(photo, body, scene, start)
    if not isinstance(shaped, str):
        return shaped, "by its outline"
    if locate is None:
        return shaped
    try:
        box = locate(scene_key)
    except Exception as error:  # the finder is extra: a failed call keeps the drawing
        return f"{shaped}; the copy finder failed ({type(error).__name__})"
    if box is None:
        return f"{shaped}; the copy finder saw no copy"
    boxed = boxed_fit(photo, body, scene, box)
    if isinstance(boxed, str):
        return f"{shaped}; {boxed}"
    return boxed, "by its outline inside the box where the copy finder saw it"


def shape_fit(photo: Pixels, body: Pixels, scene: Pixels, start: Floats) -> _Fit | str:
    """For a product with too few matching points: its copy found by look over the whole
    drawing, then lined up by the outline on the drawing's edges (shift, one size, a small
    turn). The fit (error = the outline's mean distance off the edges, points = outline points)
    or why it was not accepted."""
    outline = _outline(body)
    tried: list[tuple[Floats, float, float]] = []
    for scale, x, y in _look_places(photo, body, scene, start):
        matrix, off = _outline_fit(outline, body, scene, scale, x, y)
        tried.append((matrix, off, _copy_cover(photo, body, scene, matrix)))
    good = [t for t in tried if t[1] <= SHAPE_MOST_OFF and t[2] >= SHAPE_LEAST_COVER]
    if good:
        return _covering(photo, body, scene, outline, good)
    if not tried:
        return "no copy of its shape found"
    _, off, cover = min(tried, key=lambda t: t[1])
    return (
        f"by shape, the closest outline was {off:.1f} px off the drawing's edges and "
        f"{cover:.0%} of it on the copy"
    )


# Prototype (relight): the line told with a picture whose pasted product was relit.
RELIT = (
    "code relit the pasted product to this picture's light with a picture model, and laid the "
    "photo's outline back on it to check that its shape, size and place did not move; colours "
    "of the scene seen in its shiny surface are reflections, natural, not a colour fault"
)


def relit_or_plain(
    job: Job | None, pasted: Pixels, solid: Pixels, matrix: Floats, what: str
) -> tuple[Pixels, str]:
    """Prototype (relight): `pasted` with its pasted product (the photo's `solid` laid by
    `matrix`) relit to the picture's light (`relight.relight`), and what was done in plain
    words; the plain paste whenever the relight can't run, fails or moves the outline, with a
    notice. A picture is never lost because of the relight."""
    if not settings.FAL_KEY or os.environ.get("RELIGHT", "1") == "0":
        return pasted, ""
    laid = cv2.warpAffine(
        solid,
        np.asarray(matrix, np.float32),
        (pasted.shape[1], pasted.shape[0]),
        flags=cv2.INTER_LINEAR,
    )
    laid_mask: Pixels = np.where(np.asarray(laid) > 127, 255, 0).astype(np.uint8)
    look = (job.product.product_look if job is not None else "") or ""
    try:
        made = relight.relight(pasted, laid_mask, relight.prompt_for(look))
    except Exception as error:
        logger.exception("Relight failed")
        made = f"the relight failed ({type(error).__name__}: {error})"
    if isinstance(made, str) or not made.kept:
        if isinstance(made, str):
            why = made
        elif not made.fit.kept:
            why = f"refused by the outline test: {made.said()}"
        else:
            why = f"refused by the tint test: {made.said()}"
        if job is not None:
            notices.post_notice(
                job,
                notices.NEW_PLACE_RELIGHT_DROPPED,
                f"{what}: the pasted product was not relit, the plain paste was kept: {why}.",
                Message.Level.PROBLEM,
            )
        return pasted, f"the pasted product was not relit (the plain paste was kept): {why}"
    if job is not None:
        notices.post_notice(
            job,
            notices.NEW_PLACE_RELIT,
            f"{what}: the pasted product was relit (${relight.COST_USD * made.tries:.2f}): "
            f"{made.said()}.",
            Message.Level.INFO,
        )
    return made.pixels, RELIT
